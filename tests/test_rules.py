"""Who may print, and which pages."""

import pytest

from custom_components.print_inbox.ipp import is_local_ip
from custom_components.print_inbox.rules import page_ranges, refusal

OK = ["allowed@example.com"]


@pytest.mark.parametrize(
    ("sender", "subject", "senders", "secret", "prints"),
    [
        ("allowed@example.com", "Walrus: invoice", OK, "walrus", True),
        ("Allowed@Example.com", "Fwd: WALRUS", OK, "walrus", True),
        ("allowed@example.com", "blue\n walrus", OK, "blue walrus", True),
        ("allowed@example.com", "invoice", OK, "walrus", False),
        ("allowed@example.com", "walruses", OK, "walrus", False),
        ("other@example.com", "walrus", OK, "walrus", False),
        ("notallowed@example.com", "walrus", OK, "walrus", False),
        ("allowed@example.com", "walrus", [], "walrus", False),
        ("", "walrus", ["", " "], "walrus", False),
        ("allowed@example.com", "hello - world", OK, "", False),
        ("allowed@example.com", "walrus", OK, "  ", False),
    ],
)
def test_refusal(sender, subject, senders, secret, prints):
    assert (refusal(sender, subject, senders, secret) is None) is prints


@pytest.mark.parametrize(
    ("subject", "ranges"),
    [
        ("walrus", None),
        ("walrus landing pages", None),
        ("walrus pages 1", [(1, 1)]),
        ("walrus Page 2 - Invoice", [(2, 2)]),
        ("walrus pages: 2\u20134", [(2, 4)]),
        ("walrus pages 1, 3-5 and 7", [(1, 1), (3, 5), (7, 7)]),
        ("walrus pages1 to 3", [(1, 3)]),
    ],
)
def test_page_ranges(subject, ranges):
    assert page_ranges(subject, "walrus") == ranges


@pytest.mark.parametrize("subject", ["pages 2-", "pages 1 2", "pages 12345"])
def test_unclear_page_ranges(subject):
    with pytest.raises(ValueError, match="page range"):
        page_ranges(subject, "walrus")


def test_secret_word_is_not_read_as_a_range():
    assert page_ranges("page 9", "page 9") is None


@pytest.mark.parametrize(
    ("host", "local"),
    [
        ("192.168.1.50", True),
        ("fe80::1", True),
        ("8.8.8.8", False),
        ("printer.local", False),
        ("192.168.1.50/x", False),
        ("0.0.0.0", False),
    ],
)
def test_only_local_addresses(host, local):
    assert is_local_ip(host) is local
