"""Add a permanent contact or run a fixed practice example in the UI."""

from hashlib import sha256
from ipaddress import ip_address
import re
from urllib.parse import urlsplit

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.http import current_request

from . import DOMAIN
from .bot_flow import AdviceFlow
from .pairing import decode_code, validate_keys
from .planning import practice
from .validation import vol


_HTTP_WARNING = (
    "This page is not encrypted. Others on your network could read the code, "
    "write to you as this service and read what you answer them. They cannot answer for you."
)


def _connection_warning():
    """Describe the page where the code is entered, never use this for authorization."""
    request = current_request.get()
    unknown = "**If you use HTTP over the network**\n\n" + _HTTP_WARNING
    if request is None:
        return unknown
    # Origin describes the browser side of a reverse proxy. For requests without
    # it, use HA's normalized scheme and host, never raw forwarded headers.
    try:
        page = urlsplit(request.headers.get("Origin") or f"{request.scheme}://{request.host}")
        host = (page.hostname or "").rstrip(".")
    except ValueError:
        return unknown
    if not host or page.scheme not in ("http", "https", "ws", "wss"):
        return unknown
    if page.scheme in ("https", "wss") or host == "localhost" or host.endswith(".localhost"):
        return ""
    try:
        if ip_address(host).is_loopback:
            return ""
    except ValueError:
        pass  # A regular DNS hostname is not a loopback literal.
    return _HTTP_WARNING


def _choice(*values):
    return selector.SelectSelector({
        "options": [{"value": k, "label": v} for k, v in values],
        "mode": selector.SelectSelectorMode.LIST,
    })


def _password():
    return selector.TextSelector({"type": selector.TextSelectorType.PASSWORD, "autocomplete": "off"})


def _data(fields, custom):
    name = fields.get("name", "").strip() or "Home Assistant"
    if len(name) > 48 or re.search(r"aamio1|[A-Za-z0-9_-]{43,}|\b(?=[a-z]*[2-7])[a-z2-7]{20}\b|[\x00-\x1f]", name, re.I):
        raise ValueError("invalid_name")
    code = fields.get("code", "").strip()
    address = fields.get("address", "").strip() if custom else ""
    if address and not re.fullmatch(r"[a-z2-7]{20}", address):
        raise ValueError("invalid_address")
    if custom and (fields.get("seed") or fields.get("person")):
        if code:
            raise ValueError("mixed")
        seed, person = validate_keys(fields.get("seed", "").strip(), fields.get("person", "").strip())
    elif code.upper() == "PRACTICE":
        raise ValueError("practice_only")
    else:
        seed, person = decode_code(code)
    return name, {"connection": "permanent", "seed": seed, "person": person, "address": address}


class AamioFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """A contact is local until a user triggers an action."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return AdviceFlow()

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            if user_input["connection"] == "practice":
                return await self.async_step_practice()
            if user_input["setup"] == "custom":
                return await self.async_step_custom()
            return await self.async_step_auto()
        return self.async_show_form(step_id="user", data_schema=vol.Schema({
            vol.Required("connection", default="permanent"): _choice(
                ("permanent", "Permanent"), ("practice", "Practice")
            ),
            vol.Required("setup", default="auto"): _choice(
                ("auto", "Auto"), ("custom", "Custom")
            ),
        }))

    async def async_step_practice(self, user_input=None):
        if user_input is not None:
            await self.async_set_unique_id("practice")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title="Practice", data={"connection": "practice"})
        return self.async_show_form(
            step_id="practice", data_schema=vol.Schema({}),
            description_placeholders={"result": practice()["text"]},
        )

    async def async_step_auto(self, user_input=None):
        return await self._contact(user_input, False)

    async def async_step_custom(self, user_input=None):
        return await self._contact(user_input, True)

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_reconfigure_entry()
        if entry.data.get("connection") != "permanent":
            return self.async_abort(reason="practice_only")
        errors = {}
        if user_input is not None:
            address = user_input.get("address", "").strip()
            custom = user_input["route"] == "custom"
            if (custom and not re.fullmatch(r"[a-z2-7]{20}", address)) or (not custom and address):
                errors["address"] = "invalid_address"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={"address": address}, reason="reconfigure_successful"
                )
        # Keep the chosen route after an error. The rejected address is not sent back to the page.
        default = user_input["route"] if user_input else "custom" if entry.data.get("address") else "auto"
        return self.async_show_form(step_id="reconfigure", data_schema=vol.Schema({
            vol.Required("route", default=default): _choice(
                ("auto", "Auto (lookup by key)"), ("custom", "Custom (private address)")
            ),
            vol.Optional("address"): _password(),
        }), errors=errors)

    async def _contact(self, fields, custom):
        errors, shown = {}, None
        if fields is not None:
            try:
                name, data = _data(fields, custom)
            except ValueError as exc:
                errors["base"] = str(exc) if str(exc) in {
                    "invalid_name", "invalid_address", "mixed", "practice_only"
                } else "invalid_code"
                # Keep a valid name. Codes, keys and addresses are never sent back to the page.
                if errors["base"] != "invalid_name" and fields.get("name"):
                    shown = {"suggested_value": fields["name"]}
            else:
                # A contact is a pinned recipient. New codes must not silently change it.
                await self.async_set_unique_id(sha256(data["person"].encode()).hexdigest())
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=name, data=data)
        schema = {
            (vol.Optional if custom else vol.Required)("code"): _password(),
            vol.Optional("name", description=shown): str,
        }
        if custom:
            schema.update({
                vol.Optional("seed"): _password(),
                vol.Optional("person"): str,
                vol.Optional("address"): _password(),
            })
        return self.async_show_form(
            step_id="custom" if custom else "auto", data_schema=vol.Schema(schema), errors=errors,
            description_placeholders={"connection_warning": _connection_warning()},
        )
