# Print Inbox

A small Home Assistant integration. Email a PDF to a mailbox you use only for printing, and it prints on one printer on your local network.

Needs Home Assistant 2026.11 or newer and a printer that supports AirPrint/IPP and accepts PDF or PWG Raster at 300 or 600 dpi (300 is used if the printer takes both).

## Install

1. Add the built-in **IMAP** integration for your print mailbox. Keep the default search (`UnSeen UnDeleted`). For Gmail, use an [app password](https://support.google.com/mail/answer/185833).
2. Go to **Settings > Marketplace > Add from link**, enter `zjwilson09/print-inbox` and select **Add**. The first time, Home Assistant asks you to connect a GitHub account.
3. Open **Print Inbox** in the list and select **Install**. Restart if Home Assistant asks.
4. The setup screen opens (or use **Settings > Devices & services > Add integration > Print Inbox**). Enter the printer's IP address, the allowed senders and a secret word.
5. Press **Print test page**.

Reserve the printer's IP address in your router. To change settings later, use **Reconfigure** in the integration's three-dot menu.

## Use

Send a PDF from an allowed address with the secret word anywhere in the subject:

| Subject (secret word `walrus`) | Prints |
| --- | --- |
| `walrus` | every page |
| `Walrus pages 1` | page 1 |
| `Invoice walrus pages 2-4, 7` | pages 2, 3, 4 and 7 |

`sensor.print_inbox_last_job` is `printing`, `printed`, `sent` (the printer took the job but did not confirm the result) or `failed`. Failures also create a Home Assistant notification. For a push message, use this automation with your phone's notify action:

```yaml
triggers:
  - trigger: state
    entity_id: sensor.print_inbox_last_job
    to: failed
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: Print failed
      message: "{{ trigger.to_state.attributes.message }}"
```

## Rules and limits

- Both checks must pass: sender on the list **and** secret word in the subject. If either setting is blank, nothing prints. Refused emails are only noted in the log.
- The sender of an email can be forged, so the secret word is the real lock. It is stored in Home Assistant's configuration, and subjects can appear in its event history.
- 20 MB and 20 printed pages per email (`const.py`). Output is one-sided; raster output is grayscale.
- Each email gets one attempt, even if it fails or Home Assistant restarts. Send a new email to try again. Fingerprints of accepted emails stay in `.storage/print_inbox`, even after removal, so a reinstall does not reprint them.
- The IMAP integration announces only the newest matching email. If two arrive at the same moment, the older one can be missed, so check that each one prints.
- The PDF must be an attachment. Password-protected PDFs are refused.

## Network and credentials

This integration connects only to the printer, at a local IP address, over unencrypted IPP (port 631). It never sees your mail password: the IMAP integration fetches the mail. Home Assistant itself downloads `pypdfium2` from PyPI on install.

## Development

```sh
pip install -r tests/requirements.txt
pytest
```

The tests run a real Home Assistant core and its real IMAP code against a fake mail server and printer.
