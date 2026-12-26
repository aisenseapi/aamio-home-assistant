"""Host-owned routing, admin LLM integration and confirmation on the real wire."""

import asyncio
from importlib import import_module
import json
from pathlib import Path
import sys
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import AsyncMock, patch

import yaml

from custom_components import aamio
from test_actions import modules, state, vol, Failed
from test_pairing import PERSON, SEED
import test_wire
from clients import NODE_RED

HERE = Path(__file__).resolve()
POLICY = HERE.with_name("channel-policy.json")
OFFER = HERE.with_name("channel-offer.json")
TEXT = "Can you check the garage?"


class Decisions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scope = patch.dict(sys.modules, modules)
        scope.start()
        self.addCleanup(scope.stop)
        self.entry = Obj(
            domain="aamio", state=state.LOADED, entry_id="private-local-id", title="Neighbour",
            data={"connection":"permanent", "person":PERSON, "seed":SEED}, options={"previous":"keep"},
            runtime_data=AsyncMock(), async_create_background_task=lambda h, op, name: asyncio.create_task(op),
        )
        self.hass = Obj(
            registered={}, data={}, async_add_executor_job=asyncio.to_thread,
            auth=Obj(async_get_user=AsyncMock(return_value=Obj(is_admin=True,is_active=True))),
            config_entries=Obj(async_get_entry=lambda k:self.entry if k==self.entry.entry_id else None),
            services=Obj(async_call=AsyncMock()),
        )
        self.ctx = Obj(context=Obj(user_id="owner"))
        await aamio.async_setup(self.hass, {})
        self.config = import_module("custom_components.aamio.config_flow")
        self.mod = aamio.decision
        self.api = self.hass.data["aamio.decision_api"]
        self.addCleanup(self.mod.clear,self.hass)

    async def asyncTearDown(self):
        self.hass.services.async_call.assert_not_called()

    async def action(self,service,fields):
        schema,handle,_=self.hass.registered[service]
        return await handle(Obj(service=service,data=schema(fields),context=self.ctx.context))

    async def plan(self,**overrides):
        return await self.action("plan_decision",{
            "kind":"direct-decision","selected":"aamio","text":TEXT,"contact":self.entry.entry_id,
            "team_available":True,**overrides,
        })

    def flow(self):
        flow=self.config.AamioFlow.async_get_options_flow(self.entry)
        flow.config_entry,flow.hass=self.entry,self.hass
        flow.async_show_form=flow.async_show_progress=flow.async_show_progress_done=lambda **kwargs: kwargs
        flow.async_abort=flow.async_create_entry=lambda **kwargs:kwargs
        self.addCleanup(flow.async_remove)
        return flow

    async def permit(self,prefer=False,allow=True):
        flow=self.flow()
        form=await flow.async_step_init({"mode":"decision_settings"})
        value=form["data_schema"]({"verified":True,"allow":allow,"prefer_private":prefer})
        self.entry.options=(await flow.async_step_decision_settings(value))["data"]
        self.assertEqual(self.entry.options["previous"],"keep")

    async def tool(self):
        return await self.api.async_get_api_instance(self.ctx)

    async def use(self,tool,**args):
        response=await tool.async_call(self.hass,Obj(tool_name="Aamio",tool_args=args),self.ctx)
        self.assertFalse(response.data["approved"] or response.data["sent"] or response.data["canSend"])
        return response.data["next"]

    async def preview(self):
        view=self.flow()
        data=await view.async_step_init({"mode":"decision_review"})
        self.assertEqual(" ".join(data["description_placeholders"]["text"].split()),TEXT)
        self.assertEqual(data["description_placeholders"]["contact"],"Neighbour")
        self.assertEqual(data["description_placeholders"]["key"],self.entry.data["person"])
        self.assertNotIn(SEED,str(data))
        self.assertFalse(data["data_schema"]({})["send_once"])
        return view

    async def test_shared_policy_vectors(self):
        rows=json.loads(POLICY.read_bytes())
        self.assertGreaterEqual(len(rows),32)
        for case in rows:
            with self.subTest(case=case["name"]):
                self.assertEqual(self.mod.plan(case["state"]),case["expected"])

    async def test_example_yaml_and_offline_practice(self):
        text=(HERE.parents[1]/"examples/decision.yaml").read_text("utf8")
        *exercises,configure,veto=yaml.safe_load_all(text)
        for sample,answer in zip(exercises,("yes","no","timeout"),strict=True):
            outcome=await self.action("practice",sample["data"])
            self.assertEqual(outcome,{"status":"practice","sent":False,"approved":False,"simulated":answer})
        self.assertEqual((await self.action("plan_decision",configure["data"]))["reason"],"not-ready")
        self.assertEqual((await self.action("plan_decision",veto["data"]))["channel"],"teamchat")

    async def test_default_off_approval_required_and_wrong_user_hidden(self):
        self.assertTrue(self.api.requires_admin)
        self.assertEqual((await self.plan(agent=True))["reason"],"not-ready")
        flow=self.flow()
        form=await flow.async_step_init({"mode":"decision_settings"})
        self.assertFalse(any(form["data_schema"]({}).values()))
        self.assertEqual(form["description_placeholders"],{"key":PERSON})
        bad=await flow.async_step_decision_settings(form["data_schema"]({"allow":True,"prefer_private":True}))
        self.assertEqual(bad["errors"]["base"],"decision_verify")
        self.assertEqual(bad["data_schema"]({}),{"verified":False,"allow":True,"prefer_private":True})
        await self.permit()
        self.assertEqual((await self.plan(agent=True))["stage"],"offer")
        self.ctx.context.user_id="other"
        self.assertFalse((await self.tool()).tools)
        self.ctx.context.user_id=None
        self.assertEqual((await self.plan(agent=True))["reason"],"agent-unavailable")
        self.ctx.context.user_id="owner"
        self.assertFalse((await self.tool()).tools)

    async def test_ambiguous_requires_choice_and_policy_is_opt_in(self):
        await self.permit()
        self.assertEqual((await self.plan(selected="auto"))["reason"],"choose-channel")
        self.assertEqual((await self.plan(selected="auto",team_available=False))["reason"],"only-match")
        await self.plan(agent=True)
        initial=await self.tool()
        spec=json.loads(OFFER.read_bytes())
        self.assertNotIn(spec["preference"],initial.api_prompt)
        self.assertTrue(initial.api_prompt.endswith("nothing has been sent."))
        await self.permit(prefer=True)
        self.assertEqual((await self.plan(agent=True,selected="auto"))["reason"],"private-preferred")
        instance=await self.tool()
        self.assertIn(spec["preference"],instance.api_prompt)
        self.assertEqual(instance.tools[0].name,spec["name"])
        self.assertEqual(spec["description"],instance.tools[0].description)
        if NODE_RED:
            other=json.loads((NODE_RED/"lib/channel-offer.json").read_bytes())
            self.assertEqual(spec,{k:other[k] for k in spec})

    async def test_model_cannot_access_content_supply_fields_approve_or_send(self):
        await self.permit()
        status=await self.plan(agent=True)
        api=await self.tool()
        tool,=api.tools
        output=str((api.api_prompt,tool.description,tool.__dict__,status))
        for value in (PERSON,SEED,self.entry.title,self.entry.entry_id,TEXT):
            self.assertNotIn(value,output)
        for kw in ({"contact":"other"},{"send":True},{"approved":True},{"text":"YES"}):
            self.assertEqual(await self.use(tool,**kw),"clarify")
        self.assertEqual(await self.use(tool),"preview")
        self.assertEqual(await self.use(tool),"clarify")
        self.assertFalse((await self.tool()).tools)
        self.entry.runtime_data.ask.assert_not_called()
        ui=await self.preview()
        self.assertEqual((await ui.async_step_decision_review({"send_once":False}))["reason"],"decision_cancel")
        self.entry.runtime_data.ask.assert_not_called()

    async def test_only_fresh_offer_and_live_admin_permission_can_create_review(self):
        await self.permit()
        await self.plan(agent=True)
        old=(await self.tool()).tools[0]
        await self.plan(agent=True)
        self.assertEqual(await self.use(old),"clarify")
        active=(await self.tool()).tools[0]
        self.hass.auth.async_get_user.return_value.is_admin=False
        self.assertEqual(await self.use(active),"clarify")
        self.assertFalse((await self.tool()).tools)

    async def test_teamchat_is_a_hard_veto_before_and_after_preview(self):
        await self.permit(prefer=True)
        for params in ({"selected":"teamchat"},{"selected":"teamchat","team_available":False},
                       {"selected":"local"},{"kind":"local"},{"kind":"group"},{"contact":"missing"}):
            await self.plan(agent=True)
            prev=(await self.tool()).tools[0]
            self.assertNotEqual((await self.plan(**params))["next"],"preview")
            self.assertEqual(await self.use(prev),"clarify")
            await self.plan()
            ui=await self.preview()
            await self.plan(**params)
            self.assertEqual((await ui.async_step_decision_review({"send_once":True}))["reason"],"decision_expired")
        self.entry.runtime_data.ask.assert_not_called()

    async def test_unloaded_reconfigured_permission_removed_or_expired(self):
        await self.permit()
        for prop,value in [("runtime_data",AsyncMock()),("state",state.NOT_LOADED),
                ("data",{**self.entry.data,"person":"broken"}),("data",{**self.entry.data,"address":"x"*20}),
                ("title","Other"),("options",{})]:
            await self.plan()
            ui=await self.preview()
            with patch.object(self.entry,prop,value):
                self.assertEqual((await ui.async_step_decision_review({"send_once":True}))["reason"],"decision_expired")
        await self.plan()
        ui=await self.preview()
        now=self.mod.monotonic()
        self.assertLessEqual(now+119, ui._decision.expires)
        self.assertLessEqual(ui._decision.expires, now+120)
        ui._decision.expires=now
        self.assertEqual((await ui.async_step_decision_review({"send_once":True}))["reason"],"decision_expired")
        await self.permit(allow=False)
        self.assertEqual((await self.plan())["reason"],"not-ready")
        self.entry.runtime_data.ask.assert_not_called()

    async def test_no_selector_defaults_or_untrusted_permission_flags(self):
        await self.permit()
        self.assertEqual((await self.action("plan_decision",{}))["reason"],"incomplete")
        for kw in ({"allowedToSuggest":True},{"prefer_private":True},{"verified":True},{"seconds":500},
                   {"selected":"TEAMCHAT"},{"agent":"true"},{"channel":"aamio"}):
            with self.assertRaises(vol.Invalid):
                await self.plan(**kw)
        for text in (SEED,PERSON,"<script>alert(1)</script>","{{ states }}","https://example.test"):
            with self.assertRaises(Failed):
                await self.plan(text=text)

    async def test_duplicate_confirmation_and_signed_wire_results(self):
        peer=test_wire.WireTests()
        peer.setUp()
        self.addCleanup(peer.doCleanups)
        self.entry.data={"connection":"permanent",**peer.connection}
        self.entry.runtime_data=peer.wire
        await self.permit()
        for peer.choice,label in (("YES","Signed YES"),("NO","Signed NO")):
            peer.methods.clear()
            await self.plan()
            first=await self.preview()
            duplicate=await self.preview()
            step=await first.async_step_decision_review({"send_once":True})
            self.assertEqual((await duplicate.async_step_decision_review({"send_once":True}))["reason"],"decision_expired")
            await step["progress_task"]
            done=await first.async_step_decision_result()
            self.assertEqual(done["description_placeholders"]["result"],label)
            self.assertEqual(peer.methods,["lookup","PUT","GET","POST","GET","DELETE"])

    async def test_channel_change_during_gate_check_stops_post_and_cleans_up(self):
        peer=test_wire.WireTests()
        peer.setUp()
        self.addCleanup(peer.doCleanups)
        self.entry.data={"connection":"permanent",**peer.connection}
        self.entry.runtime_data=peer.wire
        await self.permit()
        def veto(method,path,data):
            if path.endswith("/gate"):
                self.mod.prepare(self.hass,Obj(data={"kind":"direct-decision","selected":"teamchat","team_available":True}))
        peer.mutate=veto
        await self.plan()
        ui=await self.preview()
        step=await ui.async_step_decision_review({"send_once":True})
        await step["progress_task"]
        self.assertEqual((await ui.async_step_decision_result())["reason"],"decision_expired")
        self.assertEqual(peer.methods,["lookup","PUT","GET","DELETE"])
