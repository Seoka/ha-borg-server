# SPDX-License-Identifier: GPL-3.0-or-later
"""Client für die interne API der App Borg Server."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import aiohttp

UPLOAD_TIMEOUT = aiohttp.ClientTimeout(connect=10, total=None, sock_read=3600)
DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=900, connect=10)
CHUNK = 1024 * 1024


class BorgServerError(Exception):
    """Fehler der App oder der Verbindung."""


class BorgServerAuthError(BorgServerError):
    """Token falsch."""


class BorgServerNotFound(BorgServerError):
    """Backup gibt es nicht."""


class BorgServerClient:
    """Spricht http://<app>:<port>/api/ha an."""

    def __init__(self, session: aiohttp.ClientSession, host: str, port: int, token: str) -> None:
        self._session = session
        self._base = f"http://{host}:{port}/api/ha"
        self._headers = {"Authorization": f"Bearer {token}"}

    async def _check(self, resp: aiohttp.ClientResponse) -> None:
        if resp.status < 400:
            return
        try:
            msg = (await resp.json()).get("error", resp.reason)
        except (aiohttp.ContentTypeError, json.JSONDecodeError, ValueError):
            msg = resp.reason
        if resp.status == 401:
            raise BorgServerAuthError(msg)
        if resp.status == 404:
            raise BorgServerNotFound(msg)
        raise BorgServerError(f"{resp.status}: {msg}")

    async def _json(self, method: str, path: str) -> Any:
        try:
            async with self._session.request(
                method, self._base + path, headers=self._headers, timeout=DEFAULT_TIMEOUT
            ) as resp:
                await self._check(resp)
                return await resp.json()
        except aiohttp.ClientError as err:
            raise BorgServerError(f"Borg Server nicht erreichbar: {err}") from err

    async def info(self) -> dict[str, Any]:
        return await self._json("GET", "/info")

    async def list_backups(self) -> list[dict[str, Any]]:
        return (await self._json("GET", "/backups"))["backups"]

    async def get_backup(self, backup_id: str) -> dict[str, Any]:
        return await self._json("GET", f"/backups/{backup_id}")

    async def delete_backup(self, backup_id: str) -> None:
        await self._json("DELETE", f"/backups/{backup_id}")

    async def upload(
        self,
        backup_id: str,
        metadata: dict[str, Any],
        stream: AsyncIterator[bytes],
        size: int,
        on_progress: Callable[[int], None],
    ) -> None:
        sent = 0

        async def body() -> AsyncIterator[bytes]:
            nonlocal sent
            async for chunk in stream:
                sent += len(chunk)
                on_progress(sent)
                yield chunk

        headers = {
            **self._headers,
            "X-Backup-Metadata": base64.b64encode(json.dumps(metadata).encode()).decode(),
            "Content-Type": "application/x-tar",
            "Content-Length": str(size),
        }
        try:
            async with self._session.put(
                f"{self._base}/backups/{backup_id}", data=body(), headers=headers, timeout=UPLOAD_TIMEOUT
            ) as resp:
                await self._check(resp)
        except aiohttp.ClientError as err:
            raise BorgServerError(f"Hochladen fehlgeschlagen: {err}") from err

    async def download(self, backup_id: str) -> AsyncIterator[bytes]:
        try:
            resp = await self._session.get(
                f"{self._base}/backups/{backup_id}/download", headers=self._headers, timeout=UPLOAD_TIMEOUT
            )
        except aiohttp.ClientError as err:
            raise BorgServerError(f"Herunterladen fehlgeschlagen: {err}") from err
        try:
            await self._check(resp)
        except BorgServerError:
            resp.release()
            raise

        async def iterate() -> AsyncIterator[bytes]:
            try:
                async for chunk in resp.content.iter_chunked(CHUNK):
                    yield chunk
            finally:
                resp.release()

        return iterate()
