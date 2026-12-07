# SPDX-License-Identifier: GPL-3.0-or-later
"""Archivliste des gemeinsamen Repos und Zustand je Client (für Oberfläche und MQTT)."""

import datetime as dt
import threading

from . import maintenance, naming, repo, store, transfer, usage, util


class ArchiveStatus:
    """Archivliste des Repos und Zustand je Client; liest die Liste nur nach einem neuen Commit neu."""

    def __init__(self, st: store.Store, ha_status=None, device_errors=None):
        self.store = st
        self.ha_status = ha_status or (lambda: {})
        self.device_errors = device_errors or (lambda: {})
        self.error = None
        self.size = None
        self.items = []
        self._size_stamp = None
        self._lock = threading.Lock()

    def refresh(self, force=False):
        """Archivliste neu lesen, wenn sich das Repo geändert hat (oder force)."""
        with self._lock:
            if not util.is_mounted():
                self.error = "Platte nicht eingehängt."
                self.items = []
                return self.status()
            try:
                self.items = repo.archives(force=force, template=self.store.settings()["archive_template"],
                                           clients=self.store.client_names())
                self.error = None
            except repo.RepoError as e:
                self.error = str(e)
            stamp = repo.stamp()
            if force or stamp != self._size_stamp:
                self.size = repo.total_size()
                self._size_stamp = stamp
            return self.status()

    def client_archives(self, name):
        """Archive eines Clients aus der zuletzt gelesenen Liste."""
        return [a for a in self.items if a.get("client") == name]

    def status(self):
        """Zustand je Client für Oberfläche und MQTT: Archive, letztes Backup, Puffer, Sitzung, Belegung."""
        last_maintenance = util.read_json(maintenance.MAINT_FILE, {}).get("repos", {})
        space = self._space_per_client()
        active = repo.sessions()
        buffered = self._buffer_status()
        ha = self.ha_status() or {}
        device_errors = self.device_errors() or {}
        out = {}
        for client in self.store.clients():
            name = client["name"]
            entry = self._archive_status(name)
            entry.update(maintenance=last_maintenance.get(name), active=active.get(name),
                         transferring=buffered.get("transferring") == name, space=space.get(name))
            if store.is_ha(client):
                _apply_ha(entry, name, ha)
            else:
                self._apply_buffered(entry, buffered["clients"].get(name) or {})
            if device_errors.get(name):
                entry.update(state="fehler", error=device_errors[name])
            entry["overdue"] = overdue(client, entry)
            out[name] = entry
        return out

    def _space_per_client(self):
        try:
            return usage.tracker.snapshot(self.items)["per_client"]
        except Exception:
            return {}

    @staticmethod
    def _buffer_status():
        try:
            return transfer.status()
        except Exception:
            return {"clients": {}, "transferring": None}

    def _archive_status(self, name):
        own = self.client_archives(name)
        done = [a for a in own if not a["checkpoint"]]
        last = done[-1] if done else None
        return {
            "state": "fehler" if self.error else ("ok" if done else "leer"),
            "error": self.error,
            "archives": len(done),
            "checkpoints": len(own) - len(done),
            "last_archive": last["name"] if last else None,
            "last_backup": util.iso(util.parse_time(last["time"])) if last else None,
            "size": last.get("size") if last else None,
        }

    def _apply_buffered(self, entry, pending):
        names = pending.get("archives") or {}
        finished = sorted((time or "", n) for n, time in names.items() if not naming.is_checkpoint(n))
        entry["buffered"] = {"archives": len(finished), "checkpoints": len(names) - len(finished),
                             "bytes": pending.get("bytes", 0), "names": sorted(names)} if pending else None
        if not finished:
            return
        time, name = finished[-1]
        buffered_at = util.parse_time(time + "+00:00") if time else None
        last_in_repo = util.parse_time(entry["last_backup"]) if entry["last_backup"] else None
        if buffered_at and (not last_in_repo or buffered_at > last_in_repo):
            entry.update(last_backup=util.iso(buffered_at), last_archive=name, last_buffered=True,
                         state="ok" if not self.error else entry["state"])


def _apply_ha(entry, name, ha):
    own = (ha.get("per_client") or {}).get(name) or {}
    receiving = next((r for r in ha.get("receiving") or [] if r.get("client") == name), None)
    importing = ha.get("importing") or {}
    entry["buffered"] = None
    entry["ha"] = {"pending": own.get("pending", 0), "backups": own.get("backups", 0),
                   "importing": importing.get("client", store.LOCAL_HA) == name if importing else False}
    entry["transferring"] = bool(entry["ha"]["importing"] and not importing.get("waiting"))
    if receiving:
        entry["active"] = {"state": "sichert", "since": receiving.get("since"), "bytes": receiving.get("bytes"),
                           "size": receiving.get("size"), "mode": "puffer"}
    if own.get("pending"):
        entry["buffered"] = {"archives": own["pending"], "checkpoints": 0, "bytes": 0, "names": []}
    pending_date = util.parse_time(own.get("last_backup")) if own.get("pending") else None
    last_in_repo = util.parse_time(entry["last_backup"]) if entry["last_backup"] else None
    if pending_date and (not last_in_repo or pending_date > last_in_repo):
        entry.update(last_backup=util.iso(pending_date), last_buffered=True,
                     state="ok" if entry["state"] == "leer" else entry["state"])


def overdue(c, e):
    """Ist das letzte Backup (oder, ohne Backup, das Anlegen) älter als die Grenze des Clients?"""
    hours = c.get("overdue_hours") or 0
    if not hours:
        return False
    ref = e.get("last_backup") or c.get("created_at")
    if not ref:
        return False
    return util.now() - util.parse_time(ref) > dt.timedelta(hours=hours)
