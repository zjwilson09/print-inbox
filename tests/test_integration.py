"""End to end: real Home Assistant, real imap integration, fake mail and printer."""

import struct

import pytest

from custom_components.print_inbox import ipp, job, pdf
from homeassistant.components.persistent_notification import (
    _async_get_or_create_notifications as notifications,
)
from homeassistant.helpers import entity_registry as er

from .conftest import FORM, SECRET, settle
from .test_pdf import make_pdf


def last_job(hass):
    return hass.states.get("sensor.print_inbox_last_job")


async def test_prints_once_as_raster(hass, entry, mailbox, printer):
    await mailbox.receive()
    ((attributes, document),) = printer.jobs
    assert attributes["document-format"] == [ipp.PWG]
    assert attributes["media"] == ["iso_a4_210x297mm"]
    assert document.startswith(b"RaS2")
    assert last_job(hass).state == "printed"
    assert last_job(hass).attributes["pages"] == 1

    await mailbox.announce()  # imap repeats events (initial: False)
    mailbox.restart()
    await hass.config_entries.async_reload(entry.entry_id)
    await mailbox.announce()  # and again after a restart
    assert len(printer.jobs) == 1

    # Not even after deleting older mail or reinstalling the integration
    mailbox.messages.insert(0, b"")
    await mailbox.announce()
    await hass.config_entries.async_remove(entry.entry_id)
    flow = await hass.config_entries.flow.async_init(
        "print_inbox", context={"source": "user"}
    )
    await hass.config_entries.flow.async_configure(flow["flow_id"], FORM)
    await mailbox.announce()
    assert len(printer.jobs) == 1
    assert not notifications(hass)

    await mailbox.receive(date="Mon, 07 Dec 2026 10:00:01 +0000")
    assert len(printer.jobs) == 2


@pytest.mark.parametrize(
    ("offered", "used"),
    [([], 300), ([600], 600), ([600, 300], 300), ([1200, 600], 600)],
)
async def test_uses_a_resolution_the_printer_takes(
    hass, entry, mailbox, printer, offered, used
):
    printer.dpi = offered
    await mailbox.receive()
    ((_, document),) = printer.jobs
    assert struct.unpack_from(">II", document, 4 + 276) == (used, used)


async def test_pdf_goes_straight_to_a_pdf_printer(hass, entry, mailbox, printer):
    printer.formats = [ipp.PWG, ipp.PDF]
    data = make_pdf((100, 100), (200, 200))
    await mailbox.receive(files={"a.png": b"x", "a.pdf": data, "b.pdf": data})
    assert [document for _, document in printer.jobs] == [data, data]
    await mailbox.receive(f"{SECRET} pages 1", files={"a.pdf": data})
    assert last_job(hass).attributes["pages"] == 1
    assert printer.jobs[2][1] != data


@pytest.mark.parametrize(
    "email", [{"sender": "other@example.com"}, {"subject": "no secret"}]
)
async def test_refused_email_is_never_fetched(hass, entry, mailbox, printer, email):
    printer.operations.clear()
    await mailbox.receive(**email)
    assert mailbox.fetches == 0
    assert not printer.operations
    assert not notifications(hass)


@pytest.mark.parametrize("blank", [{"senders": []}, {"secret": ""}, {"secret": " "}])
async def test_blank_settings_refuse_everything(hass, entry, mailbox, printer, blank):
    hass.config_entries.async_update_entry(entry, data={**entry.data, **blank})
    await mailbox.receive()
    await mailbox.receive(sender="", subject="")
    assert mailbox.fetches == 0
    assert not printer.jobs


@pytest.mark.parametrize(
    ("printer_setup", "email", "message"),
    [
        ({"print_status": 0x0507}, {}, "refused the job"),
        ({"job_states": [5, 8]}, {}, "stopped the job (media-empty)"),
        ({"formats": ["image/urf"]}, {}, "neither PDF nor PWG Raster"),
        ({"dpi": [1200]}, {}, "neither 300 nor 600 dpi"),
        ({"path": "/moved"}, {}, "HTTP 404"),
        ({}, {"files": {"a.png": b"x"}}, "no PDF"),
        ({}, {"files": {"a.pdf": b"x"}}, "not a PDF"),
        ({}, {"files": {"a.pdf": make_pdf(*[(9, 9)] * 21)}}, "over the limit"),
        ({}, {"subject": f"{SECRET} pages 2"}, "does not fit"),
    ],
)
async def test_failures_notify(
    hass, entry, mailbox, printer, printer_setup, email, message
):
    vars(printer).update(printer_setup)
    await mailbox.receive(**email)
    assert last_job(hass).state == "failed"
    assert message in last_job(hass).attributes["message"]
    (notification,) = notifications(hass).values()
    assert message in notification["message"]
    assert SECRET not in str(notification)
    await mailbox.announce()
    assert len(notifications(hass)) == 1  # not retried


async def test_size_limit(hass, entry, mailbox, printer, monkeypatch):
    monkeypatch.setattr(job, "MAX_BYTES", 100)
    await mailbox.receive()
    assert not printer.jobs
    assert "over" in last_job(hass).attributes["message"]


async def test_mailbox_shift_never_prints_someone_elses_pdf(
    hass, entry, mailbox, printer
):
    """If older mail is deleted mid-fetch, the position names another email."""
    await mailbox.receive()  # allowed, prints
    other = mailbox.messages[0].replace(b"allowed@", b"other@")

    def shift():
        mailbox.messages[1] = other

    async def armed(event):
        mailbox.on_fetch = shift

    hass.bus.async_listen("imap_content", armed)
    await mailbox.receive(date="Tue, 08 Dec 2026 10:00:00 +0000")
    assert len(printer.jobs) == 1
    assert "mailbox changed" in last_job(hass).attributes["message"]


async def test_restart_during_a_job_is_reported(hass, entry, mailbox, printer):
    entry.runtime_data._data["open"] = 1
    await entry.runtime_data._store.async_save(entry.runtime_data._data)
    await hass.config_entries.async_reload(entry.entry_id)
    assert last_job(hass).state == "failed"
    assert len(notifications(hass)) == 1


async def test_test_page_button(hass, entry, printer):
    button = "button.print_inbox_print_test_page"
    assert er.async_get(hass).async_get(button)
    for _ in range(2):
        await hass.services.async_call("button", "press", {"entity_id": button})
        await settle(hass)
    assert len(printer.jobs) == 2
    assert last_job(hass).attributes["source"] == "test page"
    assert (
        printer.jobs[0][1]
        == pdf.prepare(pdf.test_page(), None, 1, (210 / 25.4, 297 / 25.4), 300)[0]
    )


@pytest.mark.parametrize(
    ("change", "errors"),
    [
        ({"host": "printer.example.com"}, {"host": "not_local_ip"}),
        ({"host": "8.8.8.8"}, {"host": "not_local_ip"}),
        ({"senders": ["", " "]}, {"senders": "bad_senders"}),
        ({"senders": ["@example.com"]}, {"senders": "bad_senders"}),
        ({"secret": "  "}, {"secret": "blank_secret"}),
        ({"host": "127.0.0.2"}, {"host": "cannot_connect"}),
    ],
)
async def test_setup_errors(hass, printer, change, errors):
    flows = hass.config_entries.flow
    flow = await flows.async_init("print_inbox", context={"source": "user"})
    result = await flows.async_configure(flow["flow_id"], {**FORM, **change})
    assert result["errors"] == errors


async def test_setup_explains_an_unsupported_printer(hass, printer):
    printer.formats = ["image/urf"]
    flows = hass.config_entries.flow
    flow = await flows.async_init("print_inbox", context={"source": "user"})
    result = await flows.async_configure(flow["flow_id"], FORM)
    assert result["errors"] == {"host": "printer_error"}
    assert "image/urf" in result["description_placeholders"]["detail"]


async def test_reconfigure_finds_another_path(hass, entry, printer):
    printer.path = "/ipp/port1"
    flows = hass.config_entries.flow
    flow = await flows.async_init(
        "print_inbox", context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await flows.async_configure(flow["flow_id"], {**FORM, "secret": "otter"})
    await settle(hass)
    assert result["reason"] == "reconfigure_successful"
    assert (entry.data["path"], entry.data["secret"]) == ("/ipp/port1", "otter")


@pytest.mark.parametrize("body", [b"", b"\x01\x01\x00\x00\x00\x00\x00\x01\x04\x47\xff"])
def test_garbage_from_the_printer(body):
    with pytest.raises(ipp.PrinterError):
        ipp.parse_response(body)
