# SPDX-License-Identifier: GPL-3.0-or-later
"""Borg Server: Backup-Speicherort auf der Borg-Platte der App Borg Server."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import BorgServerAuthError, BorgServerClient, BorgServerError
from .const import CONF_TOKEN, DATA_BACKUP_AGENT_LISTENERS

type BorgServerConfigEntry = ConfigEntry[BorgServerClient]


async def async_setup_entry(hass: HomeAssistant, entry: BorgServerConfigEntry) -> bool:
    """Verbindung zur App prüfen und den Speicherort anmelden."""
    client = BorgServerClient(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_TOKEN],
    )
    try:
        info = await client.info()
    except BorgServerAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except BorgServerError as err:
        raise ConfigEntryNotReady(str(err)) from err
    if not info.get("ok"):
        raise ConfigEntryNotReady("Die Backup-Platte ist in der App Borg Server nicht eingehängt.")

    entry.runtime_data = client

    def _notify_backup_listeners() -> None:
        for listener in hass.data.get(DATA_BACKUP_AGENT_LISTENERS, []):
            listener()

    entry.async_on_unload(entry.async_on_state_change(_notify_backup_listeners))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BorgServerConfigEntry) -> bool:
    """Nichts weiter zu tun."""
    return True
