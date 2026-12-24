"""Decide whether an email may print, and which pages. No I/O, no Home Assistant."""

from collections.abc import Iterable
import hashlib
import json
import re
from typing import Any

_ITEM = r"\d{1,4}(?:\s*(?:-|to)\s*\d{1,4})?"
# The second group catches leftovers such as "pages 2-" or "pages 1 2"
_PAGES = re.compile(rf"\bpages?[\s:]*({_ITEM}(?:\s*(?:,|&|and)\s*{_ITEM})*)(-|\s*\d)?")


def _tidy(text: str) -> str:
    """Ignore case, line folding, and the long dashes phones like to insert."""
    return " ".join(re.sub("[\u2010-\u2015]", "-", text).split()).casefold()


def _secret_pattern(secret: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(_tidy(secret))}(?!\w)")


def clean_senders(senders: Iterable[str]) -> list[str]:
    """Normalize the allowed list and drop blanks."""
    return [clean for sender in senders if (clean := sender.strip().casefold())]


def refusal(
    sender: str, subject: str, senders: Iterable[str], secret: str
) -> str | None:
    """Return why an email must not print, or None if it may."""
    allowed = clean_senders(senders)
    if not allowed or not secret.strip():
        return "allowed senders or secret word is blank"
    if sender.strip().casefold() not in allowed:
        return "sender is not on the allowed list"
    if not _secret_pattern(secret).search(_tidy(subject)):
        return "secret word is not in the subject"
    return None


def page_ranges(subject: str, secret: str) -> list[tuple[int, int]] | None:
    """Read "pages 1", "page 2-4" or "pages 1,3-5". None means every page."""
    text = _secret_pattern(secret).sub(" ", _tidy(subject))
    if not (match := _PAGES.search(text)):
        return None
    if match[2]:
        raise ValueError("Could not understand the page range in the subject")
    ranges = []
    for item in re.split(r",|&|and", match[1]):
        first, _, last = item.replace("to", "-").partition("-")
        ranges.append((int(first), int(last or first)))
    return ranges


def fingerprint(email: dict[str, Any]) -> str:
    """Identify an email for "never print twice".

    The event's "uid" is really a mailbox position that shifts when mail is deleted, and
    Message-ID is only present if the user enabled headers, so neither can be used.
    """
    date = email["date"]
    key = [email["sender"], email["subject"], date and date.isoformat(), email["parts"]]
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


def pdf_parts(parts: dict[str, dict[str, str]]) -> list[str]:
    """Return the keys of the attachments that claim to be PDFs."""
    return [
        key
        for key, part in parts.items()
        if part["content_type"] == "application/pdf"
        or part["content_type"] == "application/octet-stream"
        and part.get("filename", "").lower().endswith(".pdf")
    ]
