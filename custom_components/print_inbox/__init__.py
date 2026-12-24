"""Print Inbox: print PDFs that arrive in a mailbox used only for printing."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .job import PrintInbox

PLATFORMS = [Platform.BUTTON, Platform.SENSOR]

type PrintInboxConfigEntry = ConfigEntry[PrintInbox]

# The manifest deliberately does not list imap under (after_)dependencies: that would
# start imap first, and an email waiting at startup could be announced before we listen.


async def async_setup_entry(hass: HomeAssistant, entry: PrintInboxConfigEntry) -> bool:
    """Start listening for emails."""
    inbox = entry.runtime_data = PrintInbox(hass, entry)
    await inbox.async_load()
    entry.async_on_unload(hass.bus.async_listen("imap_content", inbox.handle_email))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: PrintInboxConfigEntry) -> bool:
    """Stop listening."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
