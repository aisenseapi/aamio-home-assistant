"""Optional setup advice in a transient Home Assistant OptionsFlow."""

import asyncio
from threading import Event
from time import monotonic

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .adviser import answer, kept, prepare
from . import decision
from .decision_flow import DecisionFlow
from .planning import PlanError, lines
from .validation import vol


def _choice(*values):
    return selector.SelectSelector({
        "options": [{"value": name, "label": label} for name, label in values],
        "mode": selector.SelectSelectorMode.LIST,
    })


class AdviceFlow(DecisionFlow, config_entries.OptionsFlow):
    """Keep transient bot advice separate from the signed decision workflow."""

    def __init__(self):
        self._mode = "off"
        self._own_link = ""
        self._question = ""
        self._preview = None
        self._expires = 0.0
        self._task = None
        self._stop = Event()

    async def async_step_init(self, user_input=None):
        if self.config_entry.data.get("connection") != "permanent":
            return self.async_abort(reason="bot_practice")
        if user_input is not None:
            mode = user_input["mode"]
            if mode == "decision_settings":
                return await self.async_step_decision_settings()
            if mode == "decision_review":
                self._decision = decision.current(self.hass, "preview")
                if self._decision and self._decision.entry_id != self.config_entry.entry_id:
                    self._decision = None
                return await self.async_step_decision_review()
            if mode not in ("default", "own"):
                return self.async_abort(reason="bot_off")
            self._mode = mode
            return await self.async_step_question()
        return self.async_show_form(step_id="init", data_schema=vol.Schema({
            vol.Required("mode", default=self._mode): _choice(
                ("off", "Off"), ("decision_settings", "Signed decision settings"),
                ("decision_review", "Review a yes/no question"),
                ("default", "aamio (https://aamio.at/ask)"), ("own", "My own bot")
            )
        }), last_step=False)

    async def async_step_question(self, user_input=None):
        if self._mode not in ("default", "own") or self._stop.is_set():
            return self.async_abort(reason="bot_off")
        errors, link = {}, ""
        if user_input is not None:
            self._preview = None
            try:
                preview = await self.hass.async_add_executor_job(
                    prepare, self._mode, user_input.get("link"), user_input["question"]
                )
            except PlanError as error:
                errors["base"] = str(error)
                safe = kept(user_input)
                self._question, link = safe["question"], safe["link"]
            else:
                self._question = preview.question
                self._preview = preview
                self._expires = monotonic() + 120
                if self._mode == "own":
                    self._own_link = preview.recipient
                return await self.async_step_confirm()
        fields = {}
        if self._mode == "own":
            fields[vol.Required("link", default=link or self._own_link)] = str
        shown = {"suggested_value": self._question} if self._question else None
        fields[vol.Required("question", description=shown)] = selector.TextSelector({"multiline": True})
        return self.async_show_form(
            step_id="question", data_schema=vol.Schema(fields), errors=errors, last_step=False,
            description_placeholders={"choice": "My own bot" if self._mode == "own" else "https://aamio.at/ask"},
        )

    async def async_step_confirm(self, user_input=None):
        preview = self._preview
        if not preview or self._stop.is_set() or monotonic() >= self._expires:
            self._preview = None
            return self.async_abort(reason="bot_expired")
        if user_input is not None:
            # Consume the preview before any asynchronous work. A duplicate
            # confirmation cannot send another poke, even during a reload.
            self._preview = None
            if user_input["next"] == "change":
                return await self.async_step_init()
            if user_input["next"] != "send":
                return self.async_abort(reason="bot_off")
            self._task = self.hass.async_create_task(self._request(preview))
            if self._task.done():
                return await self.async_step_result()
            return await self.async_step_waiting()
        return self.async_show_form(
            step_id="confirm", data_schema=vol.Schema({
                vol.Required("next", default="cancel"): _choice(
                    ("cancel", "Cancel"), ("change", "Change bot or question"), ("send", "Send this question once")
                ),
            }),
            description_placeholders={
                "recipient": preview.recipient.replace("#key=", "#key=\n"), "question": lines(preview.question),
            },
        )

    async def _request(self, preview):
        try:
            async with asyncio.timeout(135):
                return await self.hass.async_add_executor_job(answer, preview, self._stop)
        except asyncio.CancelledError:
            self._stop.set()
            raise
        except TimeoutError:
            self._stop.set()
            return None, "bot_timeout"
        except PlanError as error:
            return None, str(error)
        except Exception:
            return None, "bot_failed"

    async def async_step_waiting(self, user_input=None):
        if self._task is None:
            return self.async_abort(reason="bot_expired")
        if not self._task.done():
            return self.async_show_progress(
                step_id="waiting", progress_action="asking", progress_task=self._task
            )
        return self.async_show_progress_done(next_step_id="result")

    async def async_step_result(self, user_input=None):
        if self._task is None or not self._task.done() or self._task.cancelled():
            return self.async_abort(reason="bot_expired")
        text, detail = self._task.result()
        if text is None:
            return self.async_abort(reason=detail)
        if user_input is not None:
            self._task = None
            self._question = ""
            if user_input["next"] == "again":
                return await self.async_step_init()
            return self.async_abort(reason="bot_done")
        warning = "Delivery or cleanup was not fully confirmed. Check before asking again." if detail else ""
        return self.async_show_form(
            step_id="result", data_schema=vol.Schema({
                vol.Required("next", default="close"): _choice(
                    ("close", "Finish"), ("again", "Ask a new question")
                ),
            }), description_placeholders={"suggestion": lines(text), "warning": warning},
        )

    @callback
    def async_remove(self):
        self._close_decision()
        self._stop.set()
        self._preview = None
        self._own_link = self._question = ""
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = None
