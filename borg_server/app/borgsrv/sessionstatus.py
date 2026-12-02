# SPDX-License-Identifier: GPL-3.0-or-later
"""Statusdatei einer Client-Sitzung, geschrieben vom Wächter, gelesen von der App (``repo.sessions``)."""

import datetime as dt
import json
import os
import time

PROGRESS_WRITE_INTERVAL = 10


def _utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


class SessionStatus:
    """Zustand der Verbindung für die App: /run/borgsrv/sessions/<client>.<pid>.json."""

    def __init__(self, directory, client):
        self.path = os.path.join(directory, f"{client}.{os.getpid()}.json") if directory else None
        self.data = {"client": client, "pid": os.getpid(), "state": "wartet", "reason": "client", "bytes": 0,
                     "mode": None, "since": _utc_now()}
        self.written = 0.0

    def _write(self):
        if not self.path:
            return
        self.data["updated"] = _utc_now()
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f)
            os.replace(tmp, self.path)
            self.written = time.monotonic()
        except OSError:
            self._continue_without_status_file()

    def _continue_without_status_file(self):
        self.path = None

    def set(self, state, reason=None, **extra):
        """Zustand setzen (mit Grund und weiteren Feldern) und sofort schreiben."""
        self.data["state"] = state
        self.data["reason"] = reason
        self.data.update(extra)
        self._write()

    def add(self, n):
        """Hochgeladene Bytes zählen; schreibt beim Wechsel auf „sichert“ und danach höchstens alle 10 s."""
        self.data["bytes"] += n
        if self.data["state"] != "sichert":
            self.data["state"], self.data["reason"] = "sichert", None
            self._write()
        elif time.monotonic() - self.written > PROGRESS_WRITE_INTERVAL:
            self._write()

    def remove(self):
        """Statusdatei löschen (Sitzungsende)."""
        if self.path:
            for p in (self.path, self.path + ".tmp"):
                try:
                    os.unlink(p)
                except OSError:
                    pass
