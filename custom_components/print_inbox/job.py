"""Turn an email into a print job, once."""

import asyncio
from collections.abc import Awaitable, Callable
from email.message import Message
import logging
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import pdf
from .const import (
    CONF_PATH,
    CONF_SECRET,
    CONF_SENDERS,
    DOMAIN,
    MAX_BYTES,
    MAX_PAGES,
    SIGNAL_UPDATE,
)
from .ipp import PWG, Printer, choose_format, paper
from .rules import fingerprint, page_ranges, pdf_parts, refusal

_LOGGER = logging.getLogger(__name__)


class PrintInbox:
    """Checks emails, prints them one at a time, and remembers what it did."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize."""
        self.hass = hass
        self.entry = entry
        self._lock = asyncio.Lock()
        self._store: Store[dict[str, Any]] = Store(hass, 1, DOMAIN)
        # seen: fingerprints of accepted emails; open: accepted but unfinished jobs
        self._data: dict[str, Any] = {"seen": [], "open": 0, "last": {}}

    @property
    def last(self) -> dict[str, Any]:
        """Return the last job, for the sensor."""
        return self._data["last"]

    async def async_load(self) -> None:
        """Load the history and report jobs cut off by a restart."""
        self._data = await self._store.async_load() or self._data
        if self._data["open"]:
            self._data["open"] = 0
            self._failed("email", "Home Assistant restarted before the job finished")
            await self._store.async_save(self._data)

    @callback
    def handle_email(self, event: Event) -> None:
        """Handle imap_content. Nothing is fetched unless the email passes."""
        email, config = event.data, self.entry.data
        if reason := refusal(
            email["sender"], email["subject"], config[CONF_SENDERS], config[CONF_SECRET]
        ):
            _LOGGER.warning("Refused an email: %s", reason)
            return
        # Remembered before printing: a failed email is reported, never retried
        if (key := fingerprint(email)) in self._data["seen"]:
            return
        self._data["seen"].append(key)
        self._start("email", lambda: self._fetch(email))

    @callback
    def print_test_page(self) -> None:
        """Print the built-in test page through the same path as an email."""

        async def documents() -> tuple[list[bytes], None]:
            return [pdf.test_page()], None

        self._start("test page", documents)

    @callback
    def _start(self, source: str, documents: Callable[[], Awaitable[tuple]]) -> None:
        self._data["open"] += 1
        self.entry.async_create_background_task(
            self.hass, self._run(source, documents), f"{DOMAIN} job"
        )

    async def _run(
        self, source: str, documents: Callable[[], Awaitable[tuple]]
    ) -> None:
        await self._store.async_save(self._data)
        async with self._lock:
            self._set_last("printing", source)
            try:
                pages, confirmed = await self._print(*await documents())
            except (HomeAssistantError, ValueError) as err:
                self._failed(source, str(err))
            except Exception:
                _LOGGER.exception("Unexpected error while printing")
                self._failed(source, "Unexpected error, see the Home Assistant log")
            else:
                self._set_last("printed" if confirmed else "sent", source, pages)
            self._data["open"] -= 1
            await self._store.async_save(self._data)

    async def _fetch(
        self, email: dict[str, Any]
    ) -> tuple[list[bytes], list[tuple[int, int]] | None]:
        """Get the PDFs of an email through the imap integration's actions."""
        ranges = page_ranges(email["subject"], self.entry.data[CONF_SECRET])
        if not (parts := pdf_parts(email["parts"])):
            raise ValueError("The email has no PDF attached")

        async def imap(action: str, **extra: str) -> dict[str, Any]:
            target = {"entry": email["entry_id"], "uid": email["uid"], **extra}
            return await self.hass.services.async_call(
                "imap", action, target, blocking=True, return_response=True
            )

        documents, size = [], 0
        for part in parts:
            response = await imap("fetch_part", part=part)
            message = Message()
            message["Content-Transfer-Encoding"] = (
                response["content_transfer_encoding"] or "7bit"
            )
            message.set_payload(response["part_data"])
            documents.append(message.get_payload(decode=True))
            if (size := size + len(documents[-1])) > MAX_BYTES:
                raise ValueError(f"The PDF is over {MAX_BYTES // 1024**2} MB")

        # "uid" is a position that moves down when older mail is deleted. If it still
        # points at this email now, it did during the fetches above; otherwise we may be
        # holding an attachment from someone who is not allowed to print.
        now = await imap("fetch")
        date = email["date"] and email["date"].isoformat()
        if (now["sender"], now["subject"], now["date"], now["parts"]) != (
            email["sender"], email["subject"], date, email["parts"],
        ):  # fmt: skip
            raise ValueError("The mailbox changed while fetching the email")
        return documents, ranges

    async def _print(
        self, documents: list[bytes], ranges: list[tuple[int, int]] | None
    ) -> tuple[int, bool]:
        """Prepare every document, then send them. Returns (pages, confirmed)."""
        config = self.entry.data
        printer = Printer(
            async_get_clientsession(self.hass), config[CONF_HOST], config[CONF_PATH]
        )
        attributes = await printer.query()
        mime, dpi = choose_format(attributes)
        media, inches = paper(attributes) if mime == PWG else (None, None)

        ready, pages = [], 0
        for document in documents:
            output, count = await self.hass.async_add_executor_job(
                pdf.prepare, document, ranges, MAX_PAGES - pages, inches, dpi
            )
            ready.append(output)
            pages += count

        confirmed = True
        for number, output in enumerate(ready, 1):
            try:
                confirmed &= await printer.print(output, mime, media)
            except HomeAssistantError as err:
                if len(ready) == 1:
                    raise
                raise ValueError(f"PDF {number} of {len(ready)}: {err}") from err
        return pages, confirmed

    @callback
    def _failed(self, source: str, message: str) -> None:
        _LOGGER.error("Print job failed (%s): %s", source, message)
        self._set_last("failed", source, message=message)
        persistent_notification.async_create(
            self.hass,
            f"{message}.\n\nIt will not be retried. To try again, send a new email.",
            title=f"Print Inbox: {source} failed",
        )

    @callback
    def _set_last(
        self, status: str, source: str, pages: int | None = None, message: str = ""
    ) -> None:
        self._data["last"] = {
            "status": status,
            "source": source,
            "pages": pages,
            "message": message,
            "time": dt_util.now().isoformat(timespec="seconds"),
        }
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
