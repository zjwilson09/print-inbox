"""A real Home Assistant core with its real imap integration.

Only the two ends are fake: the mail server connection and the printer.
"""

from email.message import EmailMessage
import struct
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
import pytest

from custom_components.print_inbox import ipp, pdf
from homeassistant import bootstrap, loader
from homeassistant.components.imap.coordinator import ImapDataUpdateCoordinator
from homeassistant.components.imap.services import async_setup_services
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

SENDER, SECRET = "allowed@example.com", "walrus"


@pytest.fixture
async def hass(tmp_path):
    """Boot the core; the loader finds custom_components through pythonpath."""
    hass = HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True
    hass.config_entries = ConfigEntries(hass, {})
    loader.async_setup(hass)
    await bootstrap.async_load_base_functionality(hass)
    await async_setup_component(hass, "homeassistant", {})
    await async_setup_component(hass, "network", {})  # for the shared web session
    await async_setup_component(hass, "persistent_notification", {})
    await hass.async_start()
    yield hass
    await hass.async_stop(force=True)


class FakePrinter:
    """Speaks enough IPP to record jobs."""

    def __init__(self):
        self.formats = [ipp.PWG]
        self.dpi = []  # what the printer lists; empty means it does not say
        self.path = "/ipp/print"
        self.jobs = []  # (request attributes, document)
        self.print_status = 0
        self.job_states = [9]  # served in turn, the last one repeats
        self.operations = []

    async def handle(self, request):
        """Answer one request."""
        if request.path != self.path:
            return web.Response(status=404)
        body = await request.read()
        operation = struct.unpack_from(">H", body, 2)[0]
        self.operations.append(operation)
        status, out = 0, b"\x04"
        if operation == ipp._GET_PRINTER:
            for i, name in enumerate(self.formats):
                key = "" if i else "document-format-supported"
                out += ipp._attribute(ipp._MIME, key, name)
            out += ipp._attribute(ipp._KEYWORD, "media-default", "iso_a4_210x297mm")
            for i, dpi in enumerate(self.dpi):
                key = "" if i else "pwg-raster-document-resolution-supported"
                raw = struct.pack(">iib", dpi, dpi, 3)
                out += struct.pack(f">BH{len(key)}sH", 0x32, len(key), key.encode(), 9)
                out += raw
        elif operation == ipp._PRINT_JOB:
            status = self.print_status
            if not status:
                self.jobs.append((ipp.parse_response(body)[1], document_of(body)))
                out += ipp._attribute(ipp._INTEGER, "job-id", 7)
        else:
            states = self.job_states
            state = states.pop(0) if len(states) > 1 else states[0]
            out += ipp._attribute(0x23, "job-state", state)
            out += ipp._attribute(ipp._KEYWORD, "job-state-reasons", "media-empty")
        head = struct.pack(">BBHI", 1, 1, status, 1)
        return web.Response(body=head + out + b"\x03", content_type="application/ipp")


def document_of(body):
    """Return what follows the attributes of a print request."""
    starts = [body.find(magic) for magic in (b"\x03RaS2", b"\x03%PDF")]
    return body[max(starts) + 1 :]


@pytest.fixture
async def printer(monkeypatch):
    """Run a fake printer on localhost."""
    fake = FakePrinter()
    app = web.Application(client_max_size=2**26)
    app.router.add_post("/{path:.*}", fake.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    monkeypatch.setattr(ipp, "PORT", site._server.sockets[0].getsockname()[1])
    monkeypatch.setattr(ipp, "POLL_SECONDS", 0.01)
    yield fake
    await runner.cleanup()


class Mailbox:
    """A fake IMAP connection behind the real imap coordinator and actions."""

    def __init__(self, hass):
        self.hass = hass
        self.messages = []
        self.fetches = 0
        self.on_fetch = lambda: None
        data = {"server": "mail", "username": "u", "search": "ALL", "folder": "INBOX"}
        self.entry = SimpleNamespace(
            entry_id="imap1",
            data=data,
            state=ConfigEntryState.LOADED,
            async_on_unload=lambda _: None,
        )
        self._coordinator()

    def _coordinator(self):
        self.coordinator = ImapDataUpdateCoordinator(self.hass, self, self.entry, None)

    restart = _coordinator

    async def fetch(self, position, _what):
        """Serve a raw message by position."""
        self.fetches += 1
        raw = self.messages[int(position) - 1]
        self.on_fetch()
        return SimpleNamespace(result="OK", lines=[b"", raw])

    async def announce(self, position=None):
        """Let the real coordinator parse the message and fire imap_content."""
        fetches = self.fetches
        position = position or len(self.messages)
        await self.coordinator._async_process_event(str(position))
        self.fetches = fetches
        await settle(self.hass)

    async def receive(
        self,
        subject=f"{SECRET} please",
        sender=SENDER,
        files=None,
        date="Mon, 07 Dec 2026 10:00:00 +0000",
    ):
        """Deliver an email."""
        mail = EmailMessage()
        mail["From"], mail["Subject"] = f"Someone <{sender}>", subject
        if date:
            mail["Date"] = date
        mail.set_content("hello")
        for name, data in (files or {"a.pdf": pdf.test_page()}).items():
            subtype = "pdf" if name.endswith("pdf") else "png"
            mail.add_attachment(data, "application", subtype, filename=name)
        self.messages.append(mail.as_bytes())
        await self.announce()


async def settle(hass):
    """Wait for events, then for the job tasks started by them."""
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture
async def mailbox(hass):
    """Set up the real imap actions against a fake server."""
    async_setup_services(hass)
    box = Mailbox(hass)
    get_entry = hass.config_entries.async_get_entry

    async def connect(_data):
        return SimpleNamespace(fetch=box.fetch)

    with (
        patch("homeassistant.components.imap.services.connect_to_server", connect),
        patch.object(
            hass.config_entries,
            "async_get_entry",
            lambda key: box.entry if key == "imap1" else get_entry(key),
        ),
    ):
        yield box


FORM = {"host": "127.0.0.1", "senders": [SENDER], "secret": SECRET}


@pytest.fixture
async def entry(hass, printer):
    """Install through the real setup screen."""
    flow = await hass.config_entries.flow.async_init(
        "print_inbox", context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], FORM)
    assert result["type"] == "create_entry", result
    await settle(hass)
    return result["result"]
