"""aamio contacts and explicitly triggered actions for Home Assistant."""

from importlib import import_module

DOMAIN = "aamio"


def _from_yaml(config):
    """Contacts are added on screen. Home Assistant says so to anyone who writes aamio in YAML."""
    from homeassistant.helpers.config_validation import config_entry_only_config_schema
    return config_entry_only_config_schema(DOMAIN)(config)


CONFIG_SCHEMA = _from_yaml


async def async_setup(hass, config):
    """Make actions available even when a configured contact is offline."""
    actions = await hass.async_add_executor_job(import_module, ".actions", __package__)
    actions.register(hass)
    return True


async def async_setup_entry(hass, entry):
    """Set up a local contact. No network request or listener on startup."""
    entry.runtime_data = None
    if entry.data["connection"] == "permanent":
        from .actions import open_contact
        entry.runtime_data = open_contact(hass, entry.data)
    return True


async def async_unload_entry(hass, entry):
    """Home Assistant cancels the entry's background tasks on unload."""
    from .decision import clear
    clear(hass, entry_id=entry.entry_id)
    entry.runtime_data = None
    return True
