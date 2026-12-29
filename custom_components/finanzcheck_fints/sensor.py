"""Status des Abrufs."""
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity

from .const import STATES
from .entity import FintsEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([StatusSensor(entry.runtime_data, "status")])


class StatusSensor(FintsEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATES

    @property
    def native_value(self) -> str:
        return self.manager.state

    @property
    def extra_state_attributes(self) -> dict:
        return {k: self.manager.data.get(k) for k in ("last_run", "last_success", "last_new")}
