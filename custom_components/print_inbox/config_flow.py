"""Setup screen for Print Inbox."""

from typing import Any

import probatio

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import CONF_PATH, CONF_SECRET, CONF_SENDERS, DOMAIN
from .ipp import (
    PrinterError,
    PrinterUnreachable,
    choose_format,
    find_printer,
    is_local_ip,
)
from .rules import clean_senders

SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_SENDERS): TextSelector(
            TextSelectorConfig(multiple=True)
        ),
        probatio.Required(CONF_SECRET): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
        ),
    }
)


class PrintInboxConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for the printer, the allowed senders and the secret word."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """First setup, and later changes."""
        errors: dict[str, str] = {}
        placeholders = {"detail": ""}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            senders = clean_senders(user_input[CONF_SENDERS])
            secret = user_input[CONF_SECRET].strip()
            if not is_local_ip(host):
                errors[CONF_HOST] = "not_local_ip"
            if not senders or any(
                len(sender.split("@")) != 2 or not all(sender.split("@"))
                for sender in senders
            ):
                errors[CONF_SENDERS] = "bad_senders"
            if not secret:
                errors[CONF_SECRET] = "blank_secret"
            if not errors:
                try:
                    path, attributes = await find_printer(
                        async_get_clientsession(self.hass), host
                    )
                    choose_format(attributes)
                except PrinterUnreachable:
                    errors[CONF_HOST] = "cannot_connect"
                except PrinterError as err:
                    errors[CONF_HOST] = "printer_error"
                    placeholders["detail"] = str(err)
            if not errors:
                data = {
                    CONF_HOST: host,
                    CONF_PATH: path,
                    CONF_SENDERS: senders,
                    CONF_SECRET: secret,
                }
                if self.source == SOURCE_RECONFIGURE:
                    return self.async_update_reload_and_abort(
                        self._get_reconfigure_entry(), data=data
                    )
                return self.async_create_entry(title="Print Inbox", data=data)
        elif self.source == SOURCE_RECONFIGURE:
            user_input = dict(self._get_reconfigure_entry().data)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(SCHEMA, user_input),
            errors=errors,
            description_placeholders=placeholders,
        )

    async_step_reconfigure = async_step_user
