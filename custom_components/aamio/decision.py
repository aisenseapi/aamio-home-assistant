"""Plan one signed decision. Never infer authority or a channel from model output."""

import asyncio
import base64
from dataclasses import dataclass, field
from hashlib import sha256
from time import monotonic

from homeassistant.config_entries import ConfigEntryState

from . import DOMAIN
from .adviser import _displayable
from .pairing import validate_keys
from .planning import PlanError, checked

KINDS = ("local", "group", "direct-decision", "other")
CHANNELS = ("auto", "aamio", "teamchat", "local", "other")
OPTION = "decision_suggestions"
_SLOT = DOMAIN + ".pending_decision"


def plan(state):
    """Match the shared channel policy. Only trusted structured host data belongs here."""
    def result(next_step, channel, reason):
        return {"next": next_step, "channel": channel, "reason": reason, "canSend": False}

    def clarify(reason):
        return result("clarify", None, reason)

    def other(channel):
        return result("other", channel, "different-route")

    if not isinstance(state, dict):
        return clarify("incomplete")
    kind, selected = state.get("kind"), state.get("selected")
    if kind not in KINDS or selected not in CHANNELS:
        return clarify("incomplete")
    team = state.get("teamAvailable")
    if selected == "other":
        return clarify("other-selected")
    if selected == "local":
        return other("local")
    if selected == "teamchat":
        return other("teamchat") if team is True else clarify("unavailable")
    if kind != "direct-decision":
        if selected == "auto" and kind == "local":
            return other("local")
        if selected == "auto" and kind == "group" and team is True:
            return other("teamchat")
        return clarify("wrong-purpose")
    if any(state.get(k) is not True for k in (
        "enabled", "configured", "contactVerified", "allowedToSuggest"
    )):
        return clarify("not-ready")
    if selected == "aamio":
        return result("preview", "aamio", "selected")
    prefer = state.get("preferPrivate")
    if not isinstance(team, bool) or not isinstance(prefer, bool):
        return clarify("incomplete")
    if team and not prefer:
        return clarify("choose-channel")
    return result("preview", "aamio", "private-preferred" if team else "only-match")


def contact_tag(entry):
    """Verification is an operator attestation, always tied to the exact peer key."""
    if (entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED
            or entry.runtime_data is None or entry.data.get("connection") != "permanent"):
        return None
    try:
        _, key = validate_keys(entry.data.get("seed"), entry.data.get("person"))
    except ValueError:
        return None
    return sha256(base64.urlsafe_b64decode(key + "=")).hexdigest()


def settings(entry):
    tag = contact_tag(entry)
    option = entry.options.get(OPTION) if tag else None
    if isinstance(option, dict) and option.get("verified_peer") == tag:
        return option
    return {}


def _plan(entry, kind, selected, team):
    option = settings(entry)
    return plan({
        "kind": kind, "selected": selected, "teamAvailable": team,
        "enabled": bool(option), "configured": bool(contact_tag(entry)),
        "contactVerified": bool(option), "allowedToSuggest": option.get("allow"),
        "preferPrivate": option.get("prefer_private"),
    })


@dataclass(slots=True, repr=False)
class Pending:
    """One in-memory slot. Its object identity replaces client-supplied revisions."""

    entry_id: str
    wire: object
    data: object
    options: object
    title: str
    kind: str
    selected: str
    team: bool | None
    reason: str
    question: str
    seconds: int
    user_id: str | None
    expires: float
    step: str
    revision: object = field(default_factory=object)
    timer: asyncio.TimerHandle | None = None


def clear(hass, *, entry_id=None, expected=None):
    pending = hass.data.get(_SLOT)
    if pending is None or (expected is not None and expected is not pending):
        return
    if entry_id is not None and entry_id != pending.entry_id:
        return
    hass.data.pop(_SLOT)
    pending.timer.cancel()


def current(hass, step):
    item = hass.data.get(_SLOT)
    if item is None or item.step != step:
        return None
    entry = hass.config_entries.async_get_entry(item.entry_id)
    if (monotonic() >= item.expires or entry is None or entry.runtime_data is not item.wire
            or entry.data is not item.data or entry.options is not item.options or entry.title != item.title
            or _plan(entry, item.kind, item.selected, item.team)["reason"] != item.reason):
        clear(hass, expected=item)
        return None
    return item


def prepare(hass, call):
    """Administrator action. Every new plan replaces the old one, including vetoes."""
    clear(hass)
    fields = call.data
    entry_id = fields.get("contact")
    entry = hass.config_entries.async_get_entry(entry_id) if entry_id else None
    kind, selected, team = fields.get("kind"), fields.get("selected"), fields.get("team_available")
    result = _plan(entry, kind, selected, team)
    if result["next"] != "preview":
        return result
    question = checked(fields.get("text"))
    if not _displayable(question) or not _displayable(checked(entry.title, 48)):
        raise PlanError("invalid_text")
    agent = fields.get("agent") is True
    user_id = getattr(call.context, "user_id", None)
    if agent and (not user_id or not hass.data.get(DOMAIN + ".decision_api")):
        return {**plan(None), "reason": "agent-unavailable"}
    pending = Pending(
        entry.entry_id, entry.runtime_data, entry.data, entry.options, entry.title, kind,
        selected, team, result["reason"], question, fields["seconds"], user_id,
        monotonic() + 120, "offer" if agent else "preview",
    )
    hass.data[_SLOT] = pending
    pending.timer = asyncio.get_running_loop().call_later(120, lambda: clear(hass, expected=pending))
    return {**result, "stage": pending.step, "expiresIn": 120}


def claim(hass, pending):
    """Consume the UI confirmation before awaiting any I/O."""
    if pending is None or current(hass, "preview") is not pending:
        return False
    pending.step = "sending"
    return True


def before_post(hass, pending):
    """Recheck after lookup, inbox creation and gate check. Never retry a POST."""
    if current(hass, "sending") is not pending:
        raise PlanError("decision_expired")
    clear(hass, expected=pending)
