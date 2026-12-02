# SPDX-License-Identifier: GPL-3.0-or-later
"""Backup-Speicherort „Borg Server“."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

from homeassistant.components.backup import (
    AgentBackup,
    BackupAgent,
    BackupAgentError,
    BackupNotFound,
    OnProgressCallback,
)
from homeassistant.core import HomeAssistant, callback

from . import BorgServerConfigEntry
from .api import BorgServerError, BorgServerNotFound
from .const import DATA_BACKUP_AGENT_LISTENERS, DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_get_backup_agents(hass: HomeAssistant, **kwargs: Any) -> list[BackupAgent]:
    """Einen Speicherort je eingerichtetem Borg Server."""
    entries: list[BorgServerConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    return [BorgServerBackupAgent(hass, entry) for entry in entries]


@callback
def async_register_backup_agents_listener(
    hass: HomeAssistant,
    *,
    listener: Callable[[], None],
    **kwargs: Any,
) -> Callable[[], None]:
    """Benachrichtigen, wenn Speicherorte dazukommen oder wegfallen."""
    hass.data.setdefault(DATA_BACKUP_AGENT_LISTENERS, []).append(listener)

    @callback
    def remove_listener() -> None:
        hass.data[DATA_BACKUP_AGENT_LISTENERS].remove(listener)
        if not hass.data[DATA_BACKUP_AGENT_LISTENERS]:
            del hass.data[DATA_BACKUP_AGENT_LISTENERS]

    return remove_listener


class BorgServerBackupAgent(BackupAgent):
    """Speichert HA-Backups als Borg-Archive in der App Borg Server."""

    domain = DOMAIN

    def __init__(self, hass: HomeAssistant, entry: BorgServerConfigEntry) -> None:
        super().__init__()
        self._client = entry.runtime_data
        self.name = entry.title
        self.unique_id = entry.entry_id

    async def async_download_backup(self, backup_id: str, **kwargs: Any) -> AsyncIterator[bytes]:
        try:
            return await self._client.download(backup_id)
        except BorgServerNotFound as err:
            raise BackupNotFound(f"Backup {backup_id} nicht gefunden") from err
        except BorgServerError as err:
            raise BackupAgentError(str(err)) from err

    async def async_upload_backup(
        self,
        *,
        open_stream: Callable[[], Coroutine[Any, Any, AsyncIterator[bytes]]],
        backup: AgentBackup,
        on_progress: OnProgressCallback,
        **kwargs: Any,
    ) -> None:
        try:
            await self._client.upload(
                backup.backup_id,
                backup.as_dict(),
                await open_stream(),
                backup.size,
                lambda sent: on_progress(bytes_uploaded=sent),
            )
        except BorgServerError as err:
            raise BackupAgentError(str(err)) from err
        _LOGGER.debug("Backup %s in Borg gesichert", backup.backup_id)

    async def async_delete_backup(self, backup_id: str, **kwargs: Any) -> None:
        try:
            await self._client.delete_backup(backup_id)
        except BorgServerNotFound as err:
            raise BackupNotFound(f"Backup {backup_id} nicht gefunden") from err
        except BorgServerError as err:
            raise BackupAgentError(str(err)) from err

    async def async_list_backups(self, **kwargs: Any) -> list[AgentBackup]:
        try:
            items = await self._client.list_backups()
        except BorgServerError as err:
            raise BackupAgentError(str(err)) from err
        backups = []
        for item in items:
            try:
                backups.append(AgentBackup.from_dict(item))
            except (KeyError, TypeError, ValueError) as err:
                _LOGGER.warning("Ungültige Metadaten übersprungen: %s", err)
        return backups

    async def async_get_backup(self, backup_id: str, **kwargs: Any) -> AgentBackup:
        try:
            return AgentBackup.from_dict(await self._client.get_backup(backup_id))
        except BorgServerNotFound as err:
            raise BackupNotFound(f"Backup {backup_id} nicht gefunden") from err
        except BorgServerError as err:
            raise BackupAgentError(str(err)) from err
