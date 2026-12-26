"""Operator-managed contact permission and the only confirmation path for suggestions."""

from . import decision
from .planning import PlanError, lines
from .validation import vol
from .wire import WireError


class DecisionFlow:
    _decision = None
    _decision_task = None
    _verify_tag = None

    async def async_step_decision_settings(self, user_input=None):
        entry = self.config_entry
        tag = decision.contact_tag(entry)
        if not tag:
            return self.async_abort(reason="decision_expired")
        option = decision.settings(entry)
        errors = {}
        if user_input is not None:
            if self._verify_tag != tag:
                return self.async_abort(reason="decision_expired")
            if user_input["allow"] and not user_input["verified"]:
                errors["base"] = "decision_verify"
            else:
                updated = dict(entry.options)
                updated.pop(decision.OPTION, None)
                if user_input["allow"]:
                    updated[decision.OPTION] = {
                        "verified_peer": tag, "allow": True,
                        "prefer_private": user_input["prefer_private"] is True,
                    }
                decision.clear(self.hass, entry_id=entry.entry_id)
                return self.async_create_entry(title="", data=updated)
        self._verify_tag = tag
        # After an error the boxes stay as the user left them.
        shown = user_input or {**option, "verified": bool(option)}
        return self.async_show_form(
            step_id="decision_settings", errors=errors,
            description_placeholders={"key": entry.data["person"]},
            data_schema=vol.Schema({
                vol.Required(name, default=shown.get(name) is True): bool
                for name in ("verified", "allow", "prefer_private")
            }),
        )

    async def async_step_decision_review(self, user_input=None):
        item = decision.current(self.hass, "preview")
        if (item is None or item.entry_id != self.config_entry.entry_id
                or self._decision is not item):
            return self.async_abort(reason="decision_expired")
        if user_input is not None:
            if user_input["send_once"] is not True:
                decision.clear(self.hass, expected=item)
                return self.async_abort(reason="decision_cancel")
            if not decision.claim(self.hass, item):
                return self.async_abort(reason="decision_expired")
            self._decision_task = self.config_entry.async_create_background_task(
                self.hass, self._send_decision(item), "aamio signed decision"
            )
            # A completed eager task has no progress screen to leave. Returning
            # progress_done here would reuse the confirmation as result input.
            if self._decision_task.done():
                return await self.async_step_decision_result()
            return await self.async_step_decision_waiting()
        return self.async_show_form(
            step_id="decision_review", data_schema=vol.Schema({
                vol.Required("send_once", default=False): bool,
            }),
            description_placeholders={
                "contact": lines(item.title), "key": self.config_entry.data["person"],
                "text": lines(item.question), "seconds": str(item.seconds), "reason": item.reason,
            },
        )

    async def _send_decision(self, item):
        try:
            if decision.current(self.hass, "sending") is not item:
                return "decision_expired"
            result = await item.wire.ask(
                item.question, item.seconds, True,
                before_post=lambda: decision.before_post(self.hass, item),
            )
            # Only a signed answer to this request before its deadline is meaningful.
            # Display the outcome, never act on it or pass it back to a model.
            status = result["status"]
            if ((status == "yes" and result["approved"] is True and result["text"] == "YES")
                    or (status == "no" and result["approved"] is False and result["text"] == "NO")
                    or (status == "timeout" and result["approved"] is False)):
                return status, result.get("cleanup") == "closed"
        except PlanError:
            return "decision_expired"
        except WireError:
            return "decision_error"
        finally:
            decision.clear(self.hass, expected=item)
        return "decision_error"

    async def async_step_decision_waiting(self, user_input=None):
        task = self._decision_task
        if task is None or task.cancelled():
            return self.async_abort(reason="decision_error")
        if not task.done():
            return self.async_show_progress(
                step_id="decision_waiting", progress_action="decision_asking", progress_task=task
            )
        return self.async_show_progress_done(next_step_id="decision_result")

    async def async_step_decision_result(self, user_input=None):
        task = self._decision_task
        if task is None or not task.done() or task.cancelled():
            return self.async_abort(reason="decision_error")
        outcome = task.result()
        if isinstance(outcome, str):
            return self.async_abort(reason=outcome)
        if user_input is not None:
            return self.async_abort(reason="decision_done")
        status, clean = outcome
        label = {"yes": "Signed YES", "no": "Signed NO", "timeout": "No valid reply in time"}[status]
        warning = "" if clean else "Closing the temporary inbox was not confirmed. It expires automatically."
        return self.async_show_form(
            step_id="decision_result", data_schema=vol.Schema({}),
            description_placeholders={"result": label, "warning": warning},
        )

    def _close_decision(self):
        if self._decision is not None:
            decision.clear(self.hass, expected=self._decision)
            self._decision = None
        if self._decision_task and not self._decision_task.done():
            self._decision_task.cancel()
        self._decision_task = None
