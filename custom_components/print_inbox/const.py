"""Constants for Print Inbox."""

DOMAIN = "print_inbox"
SIGNAL_UPDATE = f"{DOMAIN}_update"

CONF_SENDERS = "senders"
CONF_SECRET = "secret"
CONF_PATH = "path"

MAX_BYTES = 20 * 1024 * 1024  # all PDFs in one email together
MAX_PAGES = 20  # pages actually printed per email
