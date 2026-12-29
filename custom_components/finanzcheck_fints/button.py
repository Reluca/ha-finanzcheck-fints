"""Taste "Jetzt abrufen"."""
from homeassistant.components.button import ButtonEntity

from .entity import FintsEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([FetchButton(entry.runtime_data, "fetch")])


class FetchButton(FintsEntity, ButtonEntity):
    async def async_press(self) -> None:
        await self.manager.async_fetch()
