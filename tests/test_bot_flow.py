"""Config session tests using HA's actual current and previous schema engines."""

import asyncio
from importlib import import_module
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aamio import ask
from custom_components.aamio import adviser
from test_actions import modules
from test_adviser import Service, GOAL


class FlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scope = patch.dict(sys.modules, modules)
        scope.start()
        self.addCleanup(scope.stop)
        self.config = import_module("custom_components.aamio.config_flow")
        self.bot = Service()
        self.entry = SimpleNamespace(data={"connection":"permanent","seed":"hidden"},options={"existing":True})
        self.hass = SimpleNamespace(
            async_add_executor_job=asyncio.to_thread, async_create_task=asyncio.create_task,
            services=SimpleNamespace(async_call=AsyncMock()),bus=Mock(),
        )
        self.flow = self.new()
        self.addCleanup(self.flow.async_remove)

    def new(self):
        flow = self.config.AamioFlow.async_get_options_flow(self.entry)
        flow.config_entry = self.entry
        flow.hass = self.hass
        flow.async_show_form = flow.async_abort = lambda **kwargs: kwargs
        flow.async_show_progress_done = flow.async_show_progress = lambda **kwargs: kwargs
        return flow

    async def asyncTearDown(self):
        self.assertEqual(self.entry.options,{"existing":True})
        self.assertEqual(self.entry.data["seed"],"hidden")
        self.hass.services.async_call.assert_not_called()
        self.assertFalse(self.hass.bus.mock_calls)

    async def preview(self,mode="own"):
        initial=await self.flow.async_step_init()
        data=await self.flow.async_step_init(initial["data_schema"]({"mode":mode}))
        fields={"question":GOAL}
        if mode=="own":
            fields["link"]=self.bot.link
        return await self.flow.async_step_question(data["data_schema"](fields))

    def typed(self,form):
        return next(key.description for key in form["data_schema"].schema if key.schema=="question")

    async def test_an_error_in_one_field_keeps_the_other(self):
        first=await self.flow.async_step_init({"mode":"own"})
        self.assertIsNone(self.typed(first))
        wrong=await self.flow.async_step_question({"link":"http://192.168.1.5:11434","question":GOAL})
        self.assertEqual(wrong["errors"]["base"],"bot_link")
        self.assertEqual(self.typed(wrong),{"suggested_value":GOAL})
        self.assertNotIn("192.168",str(wrong["data_schema"]({"question":"x"})))
        long="Tell me more. "*100
        wrong=await self.flow.async_step_question({"link":self.bot.link,"question":long})
        self.assertEqual(wrong["errors"]["base"],"bot_question")
        self.assertEqual(self.typed(wrong),{"suggested_value":long})
        self.assertEqual(wrong["data_schema"]({"question":"x"})["link"],self.bot.link)

    async def test_off_is_default_and_practice_never_calls_a_bot(self):
        with patch.object(ask,"lookup") as lookup, patch.object(ask,"ask") as send:
            first=await self.flow.async_step_init()
            disabled=await self.flow.async_step_init(first["data_schema"]({}))
            self.assertEqual(disabled["reason"],"bot_off")
            self.entry.data["connection"]="practice"
            self.assertEqual((await self.flow.async_step_init({"mode":"default"}))["reason"],"bot_practice")
            lookup.assert_not_called()
            send.assert_not_called()

    async def test_reloads_and_confirmation_cannot_double_send_or_grant_permission(self):
        with patch.object(ask,"lookup",return_value=self.bot.link) as lookup, \
             patch.object(adviser.AamioClient,"http",side_effect=self.bot.http):
            confirm=await self.preview("default")
            shown=confirm["description_placeholders"]
            self.assertEqual(shown["recipient"].replace("\n",""),self.bot.link)
            self.assertEqual(" ".join(shown["question"].split()),GOAL)
            self.assertLessEqual(max(len(line) for text in shown.values() for line in text.split("\n")),46)
            self.assertEqual(self.bot.writes,[])
            self.assertEqual(confirm["data_schema"]({}),{"next":"cancel"})
            wait=await self.flow.async_step_confirm(confirm["data_schema"]({"next":"send"}))
            duplicate=await self.flow.async_step_confirm({"next":"send"})
            self.assertEqual(duplicate["reason"],"bot_expired")
            self.assertIs((await self.flow.async_step_waiting())["progress_task"],wait["progress_task"])
            await wait["progress_task"]
            lookup.assert_called_once_with()
        self.assertEqual((await self.flow.async_step_waiting())["next_step_id"],"result")
        result=await self.flow.async_step_result()
        self.assertEqual(result["description_placeholders"],{"suggestion":"YES","warning":""})
        self.assertEqual(len(self.bot.writes),2)
        self.assertEqual(len(self.bot.removals),2)
        self.assertEqual((await self.flow.async_step_result({"next":"close"}))["reason"],"bot_done")

    async def test_change_returns_to_selected_target_until_dialog_closes(self):
        preview=await self.preview()
        change=await self.flow.async_step_confirm(preview["data_schema"]({"next":"change"}))
        self.assertEqual(change["data_schema"]({}),{"mode":"own"})
        form=await self.flow.async_step_init({"mode":"own"})
        self.assertEqual(form["data_schema"]({"question":"Again"})["link"],self.bot.link)
        self.assertEqual(self.typed(form),{"suggested_value":GOAL})
        self.flow.async_remove()
        self.assertFalse(self.flow._own_link or self.flow._question)
        self.assertEqual((await self.new().async_step_init())["data_schema"]({}),{"mode":"off"})

    async def test_preview_expires_after_two_minutes_and_cancel_is_local(self):
        with patch.object(ask,"ask") as send:
            preview=await self.preview()
            self.assertEqual((await self.flow.async_step_confirm(preview["data_schema"]({})))["reason"],"bot_off")
            with patch.object(sys.modules[self.flow.__class__.__module__],"monotonic",return_value=100):
                await self.preview()
            with patch.object(sys.modules[self.flow.__class__.__module__],"monotonic",return_value=220):
                expired=await self.flow.async_step_confirm({"next":"send"})
            self.assertEqual(expired["reason"],"bot_expired")
            send.assert_not_called()

    async def test_own_bot_timeout_has_no_retry_or_fallback(self):
        with patch.object(ask,"lookup") as lookup,patch.object(ask,"ask",return_value=None) as send:
            await self.preview()
            step=await self.flow.async_step_confirm({"next":"send"})
            await step["progress_task"]
            self.assertEqual((await self.flow.async_step_result())["reason"],"bot_timeout")
            lookup.assert_not_called()
            send.assert_called_once()

    async def test_invalid_fields_never_echo_or_post_secrets(self):
        await self.flow.async_step_init({"mode":"own"})
        with patch.object(ask,"lookup") as lookup,patch.object(ask,"ask") as send:
            secret="aamio1"+"a"*109
            for field in ("question","link"):
                step=await self.flow.async_step_question({"link":self.bot.link,"question":GOAL,field:secret})
                self.assertTrue(step["errors"])
                self.assertNotIn(secret,str(step))
            lookup.assert_not_called()
            send.assert_not_called()

    async def test_remove_interrupts_waiting_task(self):
        await self.preview()
        delay=asyncio.Event()
        self.hass.async_add_executor_job=lambda *args:delay.wait()
        progress=await self.flow.async_step_confirm({"next":"send"})
        self.flow.async_remove()
        with self.assertRaises(asyncio.CancelledError):
            await progress["progress_task"]
        self.assertTrue(self.flow._stop.is_set())
        self.assertIsNone(self.flow._preview)

    async def test_options_translations_and_fenced_plain_text(self):
        options=json.loads((Path(adviser.__file__).parent/"strings.json").read_text(encoding="utf8"))["options"]
        self.assertEqual(set(options["step"]),{"init","question","confirm","result",
            "decision_settings","decision_review","decision_result"})
        self.assertIn("```\n{question}\n```",options["step"]["confirm"]["description"])
        self.assertIn("```\n{suggestion}\n```",options["step"]["result"]["description"])
        self.assertIn("asking",options["progress"])
