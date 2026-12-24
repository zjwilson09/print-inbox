"""Last job sensor."""

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import PrintInboxConfigEntry
from .const import DOMAIN, SIGNAL_UPDATE


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PrintInboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensor."""
    async_add_entities([LastJobSensor(entry)])


class LastJobSensor(SensorEntity):
    """How the last job went."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "last_job"
    _attr_icon = "mdi:printer"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["printing", "printed", "sent", "failed"]

    def __init__(self, entry: PrintInboxConfigEntry) -> None:
        """Initialize."""
        self._inbox = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_last_job"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Print Inbox",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        """Follow job updates."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_UPDATE, self.async_write_ha_state
            )
        )

    @property
    def native_value(self) -> str | None:
        """Return the status."""
        return self._inbox.last.get("status")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the details. Never includes the sender or the subject."""
        return {k: v for k, v in self._inbox.last.items() if k != "status"}
