"""The three IPP operations we need (RFC 8010/8011), over Home Assistant's aiohttp."""

import asyncio
from ipaddress import ip_address
import re
import struct
import time
from typing import Any

import aiohttp
from yarl import URL

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.network import is_local

PATHS = ("/ipp/print", "/ipp/port1", "/ipp")  # Brother uses the first two
PORT = 631
PDF = "application/pdf"
PWG = "image/pwg-raster"
JOB_TIMEOUT = 600
POLL_SECONDS = 3

_PRINT_JOB, _GET_JOB, _GET_PRINTER = 0x0002, 0x0009, 0x000B
_INTEGER, _NAME, _KEYWORD, _URI, _MIME = 0x21, 0x42, 0x44, 0x45, 0x49
_JOB_ATTRIBUTES, _END, _OPERATION = 2, 3, 1
_CANCELED, _ABORTED, _COMPLETED = 7, 8, 9

type Attributes = dict[str, list[Any]]


class PrinterError(HomeAssistantError):
    """The printer refused or failed; the message is for the user."""


class PrinterUnreachable(PrinterError):
    """The printer did not answer."""


def is_local_ip(host: str) -> bool:
    """Only literal local addresses are allowed: no DNS, nothing on the internet."""
    try:
        return is_local(ip_address(host))
    except ValueError:
        return False


def _attribute(tag: int, name: str, value: str | int) -> bytes:
    raw = struct.pack(">i", value) if isinstance(value, int) else value.encode()
    return (
        struct.pack(f">BH{len(name)}sH", tag, len(name), name.encode(), len(raw)) + raw
    )


def parse_response(body: bytes) -> tuple[int, Attributes]:
    """Return the status code and all attributes of an IPP response."""
    attributes: Attributes = {}
    values: list[Any] = []
    try:
        status, position = struct.unpack_from(">H", body, 2)[0], 8
        while (tag := body[position]) != _END:
            position += 1
            if tag < 0x10:  # start of an attribute group
                continue
            parts = []
            for _ in range(2):  # name, then value
                (length,) = struct.unpack_from(">H", body, position)
                position += 2 + length
                parts.append(body[position - length : position])
            name, raw = parts
            if name:  # an empty name adds a value to the previous attribute
                values = attributes.setdefault(name.decode(), [])
            if tag in (0x21, 0x23):  # integer, enum
                values.append(struct.unpack(">i", raw)[0])
            elif tag == 0x32:  # resolution: x, y, unit (3 = dpi)
                values.append(struct.unpack(">iib", raw))
            else:
                values.append(raw.decode(errors="replace"))
    except (struct.error, IndexError, UnicodeDecodeError) as err:
        raise PrinterError("The printer sent an answer that is not valid IPP") from err
    return status, attributes


def choose_format(printer: Attributes) -> tuple[str, int | None]:
    """Return (PDF, None) if the printer takes PDF, else (PWG, dpi).

    300 dpi is preferred, but some printers (Brother HL-L2350DW) only take 600.
    """
    formats = printer.get("document-format-supported", [])
    if PDF in formats:
        return PDF, None
    if PWG not in formats:
        raise PrinterError(
            "The printer takes neither PDF nor PWG Raster, only: "
            + (", ".join(formats) or "nothing it would name")
        )
    resolutions = printer.get("pwg-raster-document-resolution-supported")
    types = printer.get("pwg-raster-document-type-supported")
    dpi = next((d for d in (300, 600) if (d, d, 3) in (resolutions or [])), None)
    if resolutions and not dpi:
        raise PrinterError(
            "The printer takes PWG Raster at neither 300 nor 600 dpi, only: "
            f"{resolutions}"
        )
    if types and "sgray_8" not in types:
        raise PrinterError(
            f"The printer does not take 8-bit gray PWG Raster, only: {types}"
        )
    return PWG, dpi or 300


def paper(printer: Attributes) -> tuple[str, tuple[float, float]]:
    """Return the printer's default paper as (IPP name, inches), else US Letter."""
    for name in printer.get("media-default", []):
        if match := re.search(r"_([\d.]+)x([\d.]+)(in|mm)$", str(name)):
            unit = 1 if match[3] == "in" else 25.4
            size = float(match[1]) / unit, float(match[2]) / unit
            if all(1 <= side <= 17 for side in size):
                return name, size
    return "na_letter_8.5x11in", (8.5, 11)


class Printer:
    """One printer on the local network."""

    def __init__(self, session: aiohttp.ClientSession, host: str, path: str) -> None:
        """Remember where the printer is."""
        if not is_local_ip(host):
            raise PrinterError("The printer address is not on the local network")
        self._session = session
        self._url = URL.build(scheme="http", host=host, port=PORT, path=path)

    async def _request(
        self,
        operation: int,
        attributes: bytes,
        document: bytes = b"",
        limit: int = 30,
    ) -> tuple[int, Attributes]:
        body = (
            struct.pack(">BBHIB", 1, 1, operation, 1, _OPERATION)
            + _attribute(0x47, "attributes-charset", "utf-8")
            + _attribute(0x48, "attributes-natural-language", "en")
            + _attribute(_URI, "printer-uri", str(self._url.with_scheme("ipp")))
            + attributes
            + bytes([_END])
            + document
        )
        try:
            async with self._session.post(
                self._url,
                data=body,
                headers={"Content-Type": "application/ipp", "Connection": "close"},
                timeout=aiohttp.ClientTimeout(total=limit, sock_connect=10),
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise PrinterError(f"The printer answered HTTP {response.status}")
                return parse_response(await response.read())
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PrinterUnreachable("The printer did not answer") from err

    async def query(self) -> Attributes:
        """Ask what the printer can do."""
        wanted = (
            "document-format-supported",
            "media-default",
            "pwg-raster-document-resolution-supported",
            "pwg-raster-document-type-supported",
        )
        status, attributes = await self._request(
            _GET_PRINTER,
            b"".join(
                _attribute(_KEYWORD, "" if i else "requested-attributes", name)
                for i, name in enumerate(wanted)
            ),
        )
        if status >= 0x0100:
            raise PrinterError(f"The printer answered IPP error 0x{status:04x}")
        return attributes

    async def print(self, document: bytes, mime: str, media: str | None) -> bool:
        """Send one document. True if printed, False if it cannot be confirmed."""
        attributes = (
            _attribute(_NAME, "requesting-user-name", "Home Assistant")
            + _attribute(_NAME, "job-name", "Print Inbox")
            + _attribute(_MIME, "document-format", mime)
            + bytes([_JOB_ATTRIBUTES])
            + _attribute(_KEYWORD, "sides", "one-sided")
        )
        if media:
            attributes += _attribute(_KEYWORD, "media", media)
        try:
            status, job = await self._request(
                _PRINT_JOB, attributes, document, limit=JOB_TIMEOUT
            )
        except PrinterUnreachable as err:
            raise PrinterError(
                "Lost contact while sending. Check the printer before resending"
            ) from err
        if status >= 0x0100:
            raise PrinterError(f"The printer refused the job (IPP 0x{status:04x})")
        if not (job_id := job.get("job-id")):
            return False
        return await self._wait(job_id[0])

    async def _wait(self, job_id: int) -> bool:
        """Follow a job until the printer says how it ended."""
        reasons = "no status"
        deadline = time.monotonic() + JOB_TIMEOUT
        while time.monotonic() < deadline:
            try:
                status, job = await self._request(
                    _GET_JOB, _attribute(_INTEGER, "job-id", job_id)
                )
            except PrinterUnreachable:
                await asyncio.sleep(POLL_SECONDS)
                continue
            if status >= 0x0100 or not (state := job.get("job-state")):
                return False  # many printers forget a job as soon as it is done
            reasons = (
                ", ".join(map(str, job.get("job-state-reasons", []))) or "no reason"
            )
            if state[0] == _COMPLETED:
                return True
            if state[0] in (_CANCELED, _ABORTED):
                raise PrinterError(f"The printer stopped the job ({reasons})")
            await asyncio.sleep(POLL_SECONDS)
        raise PrinterError(
            f"The job is still not finished ({reasons}). It may yet print, so check "
            "paper, toner and jams before resending"
        )


async def find_printer(
    session: aiohttp.ClientSession, host: str
) -> tuple[str, Attributes]:
    """Return the IPP path that works, and the printer's attributes."""
    error = PrinterError("No IPP service found")
    for path in PATHS:
        try:
            return path, await Printer(session, host, path).query()
        except PrinterError as err:
            error = err
    raise error
