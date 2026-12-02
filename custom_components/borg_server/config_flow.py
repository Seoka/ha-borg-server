# SPDX-License-Identifier: GPL-3.0-or-later
"""Einrichtung: normalerweise automatisch über die Supervisor-Erkennung der App."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .api import BorgServerAuthError, BorgServerClient, BorgServerError
from .const import CONF_TOKEN, DOMAIN

TITLE = "Borg Server"


class BorgServerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config-Flow für Borg Server."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered: dict[str, Any] = {}

    async def _test(self, data: dict[str, Any]) -> str | None:
        client = BorgServerClient(
            async_get_clientsession(self.hass), data[CONF_HOST], data[CONF_PORT], data[CONF_TOKEN]
        )
        try:
            info = await client.info()
        except BorgServerAuthError:
            return "invalid_auth"
        except BorgServerError:
            return "cannot_connect"
        if not info.get("ok"):
            return "not_mounted"
        return None

    async def async_step_hassio(self, discovery_info: HassioServiceInfo) -> ConfigFlowResult:
        """Von der App Borg Server gemeldet."""
        cfg = discovery_info.config
        data = {CONF_HOST: cfg["host"], CONF_PORT: int(cfg["port"]), CONF_TOKEN: cfg["token"]}
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured(updates=data)
        self._discovered = data
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if (error := await self._test(self._discovered)) is None:
                return self.async_create_entry(title=TITLE, data=self._discovered)
            errors["base"] = error
        return self.async_show_form(step_id="hassio_confirm", errors=errors)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Von Hand (falls die Erkennung nicht greift)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
            if (error := await self._test(user_input)) is None:
                return self.async_create_entry(title=TITLE, data=user_input)
            errors["base"] = error
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST): str,
                    vol.Required(CONF_PORT, default=8775): int,
                    vol.Required(CONF_TOKEN): str,
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Token passt nicht mehr: die App meldet sich beim nächsten Start neu."""
        return self.async_abort(reason="reauth_via_app")
