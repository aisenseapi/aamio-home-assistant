"""Match the schema library used by the running Home Assistant release."""

from homeassistant import config_entries

if hasattr(config_entries, "probatio"):
    import probatio as vol
else:
    import voluptuous as vol
