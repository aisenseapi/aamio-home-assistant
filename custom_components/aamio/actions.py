"""Home Assistant action handlers. Only a decision reply can grant permission."""

import asyncio

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_admin_service

from . import DOMAIN
from . import decision
from .decision_api import register as register_api
from .planning import ACTIONS, PlanError, checked, practice, proposal, review, setup_prompt
from .validation import vol
from .wire import Wire, WireError


def open_contact(hass, data):
    return Wire(async_get_clientsession(hass), data["seed"], data["person"], data.get("address", ""))


def _number(value):
    if type(value) is not int or not 10 <= value <= 300:
        raise vol.Invalid("Use whole seconds from 10 to 300")
    return value


CONTACT = {vol.Required("contact"): str}
TEXT = {vol.Required("text"): str}
TIME = {vol.Optional("seconds", default=120): _number}
SHARE = {vol.Required("share"): bool}
ENTITY = vol.Match(r"^ai_task\.[a-z0-9_]+\Z")
STEPS = {vol.Optional("steps", default="3"): vol.In(("2", "3"))}
SCHEMAS = {
    "practice": {vol.Optional("decision"): vol.In(("yes", "no", "timeout"))},
    "plan_decision": {
        vol.Optional("contact"): str, vol.Optional("text"): str, **TIME,
        vol.Optional("kind"): vol.In(decision.KINDS),
        vol.Optional("selected"): vol.In(decision.CHANNELS),
        vol.Optional("team_available"): bool, vol.Optional("agent", default=False): bool,
    },
    "send": {**CONTACT, **TEXT},
    "ask": {**CONTACT, **TEXT, **TIME, vol.Optional("kind", default="decision"): vol.In(("decision", "question"))},
    "suggest": {**TEXT, **SHARE, vol.Required("model"): ENTITY},
    "team": {
        **TEXT, **SHARE, **TIME, **STEPS,
        vol.Required("writer"): str, vol.Required("reviewer"): str,
    },
    "ai_team": {
        **TEXT, **SHARE, **TIME, **STEPS,
        vol.Required("model"): ENTITY, vol.Optional("review_model"): ENTITY,
    },
}


def _contact(hass, entry_id):
    entry = hass.config_entries.async_get_entry(entry_id)
    if (
        entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED
        or entry.data.get("connection") != "permanent" or entry.runtime_data is None
    ):
        raise PlanError("choose_contact")
    return entry


async def _generate(hass, context, model, instructions, seconds, structured=False):
    if not hass.services.has_service("ai_task", "generate_data"):
        raise PlanError("no_model")
    request = {"entity_id": model, "task_name": "aamio", "instructions": instructions}
    if structured:
        request["structure"] = {
            "action": {"required": True, "selector": {"select": {"options": list(ACTIONS)}}},
            "text": {"required": True, "selector": {"text": {}}},
        }
    try:
        async with asyncio.timeout(seconds):
            response = await hass.services.async_call(
                "ai_task", "generate_data", request, context=context, blocking=True, return_response=True
            )
    except TimeoutError:
        raise PlanError("timeout") from None
    except Exception:
        raise PlanError("model_failed") from None
    if not isinstance(response, dict) or "data" not in response:
        raise PlanError("model_failed")
    return response["data"]


async def run(hass, call):
    """Resolve contacts from stored entries only. Never take routing from an answer."""
    name, data = call.service, call.data
    if name == "practice":
        if "decision" in data:
            return {"status": "practice", "simulated": data["decision"], "approved": False, "sent": False}
        return practice()
    if name == "plan_decision":
        return decision.prepare(hass, call)
    if name in ("send", "ask"):
        entry = _contact(hass, data["contact"])
        text = checked(data["text"], 5600)
        if name == "send":
            operation = entry.runtime_data.send(text)
        else:
            operation = entry.runtime_data.ask(text, data["seconds"], data["kind"] == "decision")
        return await entry.async_create_background_task(hass, operation, "aamio " + name)

    if data["share"] is not True:
        raise PlanError("share_required")
    if name == "suggest":
        prompt = setup_prompt(data["text"])
        return proposal(await _generate(hass, call.context, data["model"], prompt, 60, True))

    if name == "team":
        first = _contact(hass, data["writer"])
        second = _contact(hass, data["reviewer"])
        if first.data["person"] == second.data["person"]:
            raise PlanError("same_contact")

        def worker(entry):
            async def request(prompt, seconds):
                if _contact(hass, entry.entry_id) is not entry:
                    raise PlanError("choose_contact")
                response = await entry.async_create_background_task(
                    hass, entry.runtime_data.ask(prompt, seconds, False), "aamio review"
                )
                if response["status"] != "answered":
                    raise PlanError("timeout")
                if response["cleanup"] != "closed":
                    raise PlanError("cleanup")
                return response["text"]
            return request

        writer, reviewer = worker(first), worker(second)
    elif name == "ai_team":
        def model(entity_id):
            async def generate(prompt, seconds):
                return await _generate(hass, call.context, entity_id, prompt, seconds)
            return generate

        writer = model(data["model"])
        reviewer = model(data.get("review_model", data["model"]))
    else:
        raise PlanError("invalid_action")

    def progress(stage):
        hass.bus.async_fire(
            "aamio_progress", {"stage": stage, "action": name}, context=call.context
        )

    result = await review(data["text"], writer, reviewer, int(data["steps"]), data["seconds"], progress)
    progress("done")
    return result


def register(hass):
    register_api(hass)

    async def handle(call):
        try:
            return await run(hass, call)
        except (WireError, PlanError) as exc:
            key = exc.code if isinstance(exc, WireError) else str(exc)
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=key) from None

    for name, fields in SCHEMAS.items():
        async_register_admin_service(
            hass, DOMAIN, name, handle, schema=vol.Schema(fields, extra=vol.PREVENT_EXTRA),
            supports_response=SupportsResponse.OPTIONAL if name == "send" else SupportsResponse.ONLY,
        )
