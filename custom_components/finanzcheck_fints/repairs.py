"""Reparatur "PIN eingeben": Die PIN geht direkt in den Arbeitsspeicher und steht nie in Automationen oder Protokollen."""
from __future__ import annotations

import voluptuous as vol
from homeassistant.components.repairs import RepairsFlow

from .config_flow import PASSWORD


class PinRepair(RepairsFlow):
    def __init__(self, entry_id: str) -> None:
        self.entry_id = entry_id

    async def async_step_init(self, user_input=None):
        return await self.async_step_pin()

    async def async_step_pin(self, user_input=None):
        entry = self.hass.config_entries.async_get_entry(self.entry_id)
        if entry is None or not hasattr(entry, "runtime_data"):
            return self.async_abort(reason="not_loaded")
        if user_input is not None:
            await entry.runtime_data.async_set_pin(user_input["pin"])
            return self.async_create_entry(title="", data={})
        return self.async_show_form(step_id="pin", data_schema=vol.Schema({vol.Required("pin"): PASSWORD}))


async def async_create_fix_flow(hass, issue_id, data):
    return PinRepair(data["entry_id"])
