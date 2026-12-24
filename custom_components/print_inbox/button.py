"""Test page button."""

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import PrintInboxConfigEntry
from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PrintInboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the button."""
    async_add_entities([TestPageButton(entry)])


class TestPageButton(ButtonEntity):
    """Prints a test page. The result shows up in the last job sensor."""

    _attr_has_entity_name = True
    _attr_translation_key = "test_page"
    _attr_icon = "mdi:printer-check"

    def __init__(self, entry: PrintInboxConfigEntry) -> None:
        """Initialize."""
        self._inbox = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_test_page"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Print Inbox",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_press(self) -> None:
        """Start the test page."""
        self._inbox.print_test_page()
