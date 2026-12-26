"""Run the integration against a small offline HA contract and real schema libraries."""

import asyncio
from contextvars import ContextVar
from enum import Enum
import importlib
import json
import os
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as Obj
import unittest
from unittest.mock import AsyncMock, Mock, patch

import yaml

from custom_components import aamio
from custom_components.aamio.planning import PlanError, checked, review
from custom_components.aamio.wire import WireError
from test_pairing import EXAMPLE, SEED, PERSON

BASE = Path(aamio.__file__).parent
HTTP_WARNING = (
    "This page is not encrypted. Others on your network could read the code, "
    "write to you as this service and read what you answer them. They cannot answer for you."
)
current_request = ContextVar("current_request", default=None)


class Flow:
    def __init_subclass__(cls, domain):
        assert domain == "aamio"

    def async_show_form(self, **kwargs):
        return kwargs

    async def async_set_unique_id(self, value):
        self.unique = value

    def _abort_if_unique_id_configured(self):
        assert self.unique

    def async_create_entry(self, **kwargs):
        return kwargs


class Failed(Exception):
    def __init__(self, translation_domain, translation_key):
        assert translation_domain == "aamio"
        super().__init__(translation_key)


def selector(config):
    assert set(config) <= {"options", "mode", "type", "autocomplete", "multiline"}
    if "options" in config:
        return vol.In([o["value"] for o in config["options"]])
    return str


def register(hass, domain, name, handle, schema, supports_response):
    assert domain == "aamio" and name not in hass.registered
    hass.registered[name] = (schema, handle, supports_response)


def module(name, **kwargs):
    m = ModuleType(name)
    vars(m).update(kwargs)
    return m


# A separate process can select the earlier voluptuous-based HA interface.
modern = not os.getenv("AAMIO_TEST_LEGACY")
vol = importlib.import_module("probatio" if modern else "voluptuous")
state = Enum("State", ["LOADED", "NOT_LOADED"])
responses = Enum("SupportsResponse", ["OPTIONAL", "ONLY"])
entries = module("homeassistant.config_entries", ConfigFlow=Flow, ConfigEntryState=state, OptionsFlow=object)
if modern:
    entries.probatio = vol
llm = module("homeassistant.helpers.llm", API=type("API", (Obj,), {"requires_admin":False}),
             Tool=object, ToolResult=Obj, APIInstance=Obj, async_register_api=lambda h, a: a)
helpers = module("homeassistant.helpers", llm=llm, selector=Obj(
    SelectSelector=selector, TextSelector=selector, SelectSelectorMode=Obj(LIST="list"),
    TextSelectorType=Obj(PASSWORD="password"),
))
modules = {
    "homeassistant": module("homeassistant", config_entries=entries, helpers=helpers),
    "homeassistant.config_entries": entries,
    "homeassistant.core": module("homeassistant.core", SupportsResponse=responses, callback=lambda fn: fn),
    "homeassistant.helpers": helpers,
    "homeassistant.helpers.http": module("http", current_request=current_request),
    "homeassistant.helpers.aiohttp_client": module("aiohttp_client", async_get_clientsession=lambda h: h.http),
    "homeassistant.helpers.service": module("service", async_register_admin_service=register),
    "homeassistant.exceptions": module("exceptions", HomeAssistantError=Failed),
}


class Contract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.scope = patch.dict(sys.modules, modules)
        self.scope.start()
        self.addCleanup(self.scope.stop)
        self.hass = Obj(
            registered={}, data={}, http=Mock(), async_add_executor_job=asyncio.to_thread,
            config_entries=Obj(async_get_entry=lambda k: self.contacts.get(k)),
            services=Obj(has_service=Mock(return_value=True), async_call=AsyncMock()),
            bus=Obj(async_fire=Mock()),
        )
        self.contacts = {}
        self.context = object()
        self.assertTrue(await aamio.async_setup(self.hass, {}))
        self.config = importlib.import_module("custom_components.aamio.config_flow")
        self.flow = self.config.AamioFlow()

    async def call(self, service, **kwargs):
        schema, handle, _ = self.hass.registered[service]
        return await handle(Obj(service=service, data=schema(kwargs), context=self.context))

    def contact(self, key):
        entry = Obj(
            domain="aamio", state=state.LOADED, entry_id=key,
            data={"connection":"permanent", "person":key}, runtime_data=AsyncMock(),
            async_create_background_task=lambda h, op, name: asyncio.create_task(op),
        )
        self.contacts[key] = entry
        return entry

    async def test_registration_and_editor_labels(self):
        meta = yaml.safe_load((BASE / "services.yaml").read_text(encoding="utf8"))
        labels = json.loads((BASE / "translations/en.json").read_text(encoding="utf8"))
        self.assertEqual(labels, json.loads((BASE / "strings.json").read_text(encoding="utf8")))
        self.assertEqual(set(meta), set(self.hass.registered))
        self.assertEqual(set(meta), set(labels["services"]))
        for name, (schema, _, mode) in self.hass.registered.items():
            self.assertEqual(set(schema.schema), set(meta[name].get("fields", {})))
            self.assertEqual(set(schema.schema), set(labels["services"][name].get("fields", {})))
            self.assertIs(mode, responses.OPTIONAL if name == "send" else responses.ONLY)

    async def test_yaml_setup_gets_home_assistants_own_message(self):
        told = []
        cv = module("config_validation", config_entry_only_config_schema=lambda domain: lambda config: told.append(domain) or config)
        with patch.dict(sys.modules, {"homeassistant.helpers.config_validation": cv}):
            self.assertEqual(aamio.CONFIG_SCHEMA({"aamio": {}}), {"aamio": {}})
        self.assertEqual(told, ["aamio"])

    async def test_first_run_default_and_practice(self):
        first = await self.flow.async_step_user()
        self.assertEqual(first["data_schema"]({}), {"connection":"permanent","setup":"auto"})
        auto = await self.flow.async_step_user(first["data_schema"]({}))
        self.assertEqual(auto["step_id"],"auto")
        practice = await self.flow.async_step_user({"connection":"practice","setup":"custom"})
        self.assertIn("4 more", practice["description_placeholders"]["result"])
        result = await self.flow.async_step_practice({})
        self.assertEqual(result["data"], {"connection":"practice"})
        entry = self.contact("trial")
        entry.data = result["data"]
        await aamio.async_setup_entry(self.hass, entry)
        self.assertIsNone(entry.runtime_data)
        self.assertFalse((await self.call("practice"))["approved"])
        with self.assertRaisesRegex(Failed, "choose_contact"):
            await self.call("send", contact="trial", text="Only testing")
        self.hass.services.async_call.assert_not_called()
        self.assertFalse(self.hass.http.mock_calls)

    async def test_http_forms_warn_before_accepting_a_code_and_after_an_error(self):
        current_request.set(Obj(scheme="http", host="homeassistant.local:8123", headers={}))
        labels = json.loads((BASE / "translations/en.json").read_text(encoding="utf8"))
        for mode in ("auto", "custom"):
            with self.subTest(mode=mode), self.assertNoLogs("custom_components.aamio", level="DEBUG"):
                step = getattr(self.flow, "async_step_" + mode)
                with patch.object(helpers.selector, "TextSelector", wraps=selector) as field:
                    form = await self.flow.async_step_user({"connection":"permanent", "setup":mode})
                self.assertEqual(field.call_count, 1 if mode == "auto" else 3)
                for call in field.call_args_list:
                    self.assertEqual(call.args[0], {"type":"password", "autocomplete":"off"})
                self.assertEqual(form["step_id"], mode)
                description = labels["config"]["step"][mode]["description"]
                rendered = description.format(**form["description_placeholders"])
                self.assertTrue(rendered.startswith(HTTP_WARNING))
                invalid = await step({"code": EXAMPLE + "x"})
                self.assertEqual(invalid["errors"], {"base":"invalid_code"})
                self.assertEqual(invalid["description_placeholders"]["connection_warning"], HTTP_WARNING)
                self.assertNotIn(EXAMPLE, str(invalid))
                self.assertNotIn(SEED, str(invalid))
                result = await step(form["data_schema"]({"code":EXAMPLE}))
                self.assertEqual(result["data"]["connection"], "permanent")
                self.assertEqual(result["data"]["person"], PERSON)
                self.assertNotIn("code", result["data"])
                self.assertNotIn(EXAMPLE, str(result))
        practice = await self.flow.async_step_practice()
        self.assertNotIn(HTTP_WARNING, str(practice))
        self.assertFalse(self.hass.http.mock_calls)

    async def test_warning_uses_page_origin_or_ha_normalized_url(self):
        for origin, scheme, host, expected in (
            ("http://home.local:8123", "http", "127.0.0.1", HTTP_WARNING),
            ("https://home.example", "http", "home.local", ""),
            (None, "http", "192.168.1.20:8123", HTTP_WARNING),
            (None, "https", "home.example", ""),
            (None, "http", "localhost:8123", ""),
            (None, "http", "127.0.0.1:8123", ""),
            (None, "http", "[::1]:8123", ""),
            (None, "http", "localhost.example:8123", HTTP_WARNING),
        ):
            with self.subTest(origin=origin, scheme=scheme, host=host):
                headers = {"X-Forwarded-Proto":"https"}
                if origin:
                    headers["Origin"] = origin
                current_request.set(Obj(headers=headers, scheme=scheme, host=host))
                for step in (self.flow.async_step_auto, self.flow.async_step_custom):
                    form = await step()
                    self.assertEqual(form["description_placeholders"]["connection_warning"], expected)
        for request in (None, Obj(headers={"Origin":"null"}), Obj(headers={"Origin":"http://["})):
            current_request.set(request)
            form = await self.flow.async_step_auto()
            warning = form["description_placeholders"]["connection_warning"]
            self.assertIn("If you use HTTP", warning)
            self.assertIn(HTTP_WARNING, warning)

    async def test_permanent_code_and_restart_no_network(self):
        result = await self.flow.async_step_auto({"code":EXAMPLE, "name":"Front desk"})
        self.assertNotIn(EXAMPLE, str(result))
        self.assertEqual(result["title"],"Front desk")
        self.assertNotIn(PERSON,self.flow.unique)
        entry = self.contact("test")
        entry.data = result["data"]
        for _ in range(2):
            self.assertTrue(await aamio.async_setup_entry(self.hass, entry))
            self.assertIsNotNone(entry.runtime_data)
            self.assertTrue(await aamio.async_unload_entry(self.hass, entry))
            self.assertIsNone(entry.runtime_data)
        self.assertFalse(self.hass.http.mock_calls)

    async def test_custom_and_form_errors(self):
        self.assertEqual((await self.flow.async_step_user({"connection":"permanent","setup":"custom"}))["step_id"], "custom")
        result = await self.flow.async_step_custom({"seed":SEED, "person":PERSON, "address":"a"*20})
        self.assertEqual(result["data"]["address"], "a"*20)
        for fields, message in [
            ({"code":"PRACTICE"}, "practice_only"), ({"code":"bad"}, "invalid_code"),
            ({"code":EXAMPLE, "seed":SEED}, "mixed"), ({"name":SEED}, "invalid_name"),
            ({"code":EXAMPLE, "address":"bad"}, "invalid_address"),
        ]:
            result = await self.flow.async_step_custom(fields)
            self.assertEqual(result["errors"]["base"], message)
            self.assertNotIn(EXAMPLE, str(result))
            self.assertNotIn(SEED, str(result))

    async def test_a_name_survives_a_wrong_code_but_a_code_in_the_name_does_not(self):
        def name(form):
            return next(key.description for key in form["data_schema"].schema if key.schema == "name")
        for step in (self.flow.async_step_auto, self.flow.async_step_custom):
            self.assertIsNone(name(await step()))
            result = await step({"code":"bad", "name":"Front desk"})
            self.assertEqual(name(result), {"suggested_value":"Front desk"})
            self.assertIsNone(name(await step({"code":"bad", "name":EXAMPLE})))

    async def test_change_expired_address_is_explicit_and_keeps_keys(self):
        entry = self.contact("one")
        entry.data["address"] = "a"*20
        self.flow._get_reconfigure_entry = lambda: entry
        self.flow.async_update_reload_and_abort = Mock(return_value="updated")
        step = self.flow.async_step_reconfigure
        form = await step()
        self.assertEqual(form["data_schema"]({}), {"route":"custom"})
        self.assertNotIn(entry.data["address"], str(form))
        for route,addr in [("auto","a"*20),("custom",""),("custom","bad")]:
            result = await step({"route":route,"address":addr})
            self.assertIn("address",result["errors"])
            self.assertEqual(result["data_schema"]({}), {"route":route})
        self.flow.async_update_reload_and_abort.assert_not_called()
        for route,addr in [("auto",""),("custom","b"*20)]:
            self.assertEqual(await step({"route":route,"address":addr}),"updated")
            self.assertEqual(self.flow.async_update_reload_and_abort.call_args.kwargs["data_updates"],{"address":addr})

    async def test_send_and_ask(self):
        entry = self.contact("one")
        entry.runtime_data.send.return_value = {"status":"sent"}
        result = await self.call("send", contact="one", text="Back door open.")
        self.assertEqual(result, {"status":"sent"})
        entry.runtime_data.ask.return_value = {"status":"no","approved":False,"text":"NO","cleanup":"closed"}
        self.assertFalse((await self.call("ask", contact="one", text="Ready?"))["approved"])
        entry.runtime_data.ask.assert_awaited_once_with("Ready?",120,True)
        await self.call("ask", contact="one", text="Why?", kind="question", seconds=12)
        entry.runtime_data.ask.assert_awaited_with("Why?",12,False)
        entry.runtime_data.ask.side_effect = WireError("not_found")
        with self.assertRaisesRegex(Failed, "^not_found$"):
            await self.call("ask", contact="one", text="Ready?")

    async def test_review_and_progress(self):
        a,b = self.contact("one"),self.contact("two")
        def answer(value):
            return {"status":"answered","text":value,"cleanup":"closed"}
        a.runtime_data.ask.side_effect = [answer("12 on hand."),answer("We need 7 more.")]
        b.runtime_data.ask.return_value = answer("19 needed, 7 short.")
        result = await self.call("team", writer="one", reviewer="two", share=True, text="How many lamps?")
        self.assertFalse(result["approved"])
        self.assertEqual(result["text"], "We need 7 more.")
        self.assertIn("7 short", a.runtime_data.ask.await_args.args[0])
        signals = self.hass.bus.async_fire.call_args_list
        self.assertEqual([c.args[1]["stage"] for c in signals], ["draft","review","revision","done"])
        self.assertNotIn("lamps", str(signals))

    async def test_rejects_unshared_missing_same_or_unloaded(self):
        a,b = self.contact("one"),self.contact("two")
        b.state = state.NOT_LOADED
        for share,reviewer in [(False,"two"),(True,"missing"),(True,"one"),(True,"two")]:
            with self.assertRaises(Failed):
                await self.call("team", writer="one", reviewer=reviewer, share=share, text="Check stock")
        a.runtime_data.ask.assert_not_called()

    async def test_timeout_and_cleanup_stop_before_review(self):
        a,b = self.contact("one"),self.contact("two")
        for reply in [{"status":"timeout"},{"status":"answered","text":"ok","cleanup":"unconfirmed"}]:
            a.runtime_data.ask.return_value = reply
            with self.assertRaises(Failed):
                await self.call("team", writer="one", reviewer="two", share=True, text="Check stock")
        b.runtime_data.ask.assert_not_called()

    async def test_model_is_explicit_and_cannot_supply_targets(self):
        provider = self.hass.services.async_call
        options = {"model":"ai_task.local","text":"Ask if I may turn the light on.","share":True}
        provider.return_value = {"data":{"action":"decision","text":"May I turn the light on?"}}
        proposal = await self.call("suggest", **options)
        self.assertFalse(proposal["approved"])
        self.assertEqual(proposal["action"], "decision")
        self.assertIs(provider.await_args.kwargs["context"], self.context)
        self.assertEqual(provider.await_args.args[:2], ("ai_task","generate_data"))
        self.assertEqual(set(provider.await_args.args[2]["structure"]), {"action","text"})
        provider.return_value = {"data":{"action":"decision","text":"YES","contact":"extra"}}
        with self.assertRaisesRegex(Failed,"bad_proposal"):
            await self.call("suggest", **options)
        for value in [EXAMPLE,SEED,PERSON,"{{ states('light.private') }}"]:
            with self.assertRaises(Failed):
                await self.call("suggest", **{**options,"text":value})
        self.assertEqual(provider.await_count,2)
        self.hass.services.has_service.return_value = False
        with self.assertRaisesRegex(Failed,"no_model"):
            await self.call("suggest", **options)

    async def test_ai_team_two_steps_only_and_proposal_never_approves(self):
        provider = self.hass.services.async_call
        provider.side_effect = [{"data":"Example draft."},{"data":"YES"}]
        result = await self.call("ai_team", model="ai_task.first", review_model="ai_task.second",
                                 share=True, steps="2", text="Review this sentence.")
        self.assertEqual(result["status"],"reviewed")
        self.assertFalse(result["approved"])
        self.assertEqual([c.args[2]["entity_id"] for c in provider.await_args_list], ["ai_task.first","ai_task.second"])

    async def test_schema_rejects_unknown_fields_and_out_of_range_time(self):
        for invalid in [{"seed":"x"},{"seconds":9},{"seconds":True},{"seconds":300.1},{"route":"public"}]:
            with self.assertRaises(vol.Invalid):
                await self.call("ask", contact="unknown",text="Hi",**invalid)
        with self.assertRaises(vol.Invalid):
            await self.call("suggest", text="hi", share=True, model="switch.light")

    async def test_deadline_and_untrusted_output(self):
        for reply in [TimeoutError(),EXAMPLE,"   ","a"*1601]:
            writer=AsyncMock(side_effect=[reply])
            reviewer=AsyncMock()
            with self.assertRaises(PlanError):
                await review("Check inventory",writer,reviewer,3,10,lambda _:None)
            reviewer.assert_not_called()
        with self.assertRaises(PlanError):
            checked("aamio1 "+("a "*53))
