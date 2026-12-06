# SPDX-License-Identifier: GPL-3.0-or-later
"""Eingang der Syncthing-Clients als borg-Archiv sichern.

Ein Hintergrund-Thread hält Syncthing am Laufen (``syncthing``), gleicht Geräte und
Ordner mit den Clients ab und sichert den Eingang eines Clients mit ``borg create``
ins gemeinsame Repo, sobald

* sich seit dem letzten Archiv etwas geändert hat, alle Ordner abgeglichen sind und
  seit der letzten Änderung ``QUIET_SECONDS`` vergangen sind (höchstens einmal je
  ``MIN_INTERVAL_SECONDS``), oder
* sich nichts geändert hat, das Gerät seit dem letzten Archiv aber verbunden war und
  das letzte Archiv älter als ``HEARTBEAT_SECONDS`` ist. So heißt „überfällig“ beim
  Syncthing-Client: das Gerät war zu lange nicht da.

Name nach dem Schema der App, Aufbewahrung wie bei allen Clients in der Wartung.
Welche Ordnerstände schon gesichert sind, steht auf der Platte (``.borgsrv/inbox.json``).
"""

import os
import subprocess
import threading

from . import naming, repo, store, syncthing, util

QUIET_SECONDS = int(os.environ.get("INBOX_QUIET_SECONDS", "300"))
MIN_INTERVAL_SECONDS = int(os.environ.get("INBOX_MIN_INTERVAL_SECONDS", "3600"))
HEARTBEAT_SECONDS = 24 * 3600
TICK_SECONDS = int(os.environ.get("INBOX_TICK_SECONDS", "30"))
COMPRESSION = "auto,zstd,3"
EXCLUDES = ("*/.stfolder", "*/.stversions", "*/.syncthing.*.tmp", "*/~syncthing~*.tmp")
SYNCED_STATES = ("idle",)


def state_file():
    """Gesicherte Ordnerstände je Client (auf der Platte, gehört zum Repo)."""
    return os.path.join(repo.WORK, "inbox.json")


def _memory_of(memories, name):
    return memories.setdefault(name, {"archived": {}, "observed": {}, "changed_at": None, "last_archive": None})


def observe(memory, view, now):
    """Neue Ordnerstände merken; ändert sich einer, beginnt die Ruhezeit neu."""
    current = {f["id"]: f["sequence"] for f in view.get("folders") or []}
    if current != memory["observed"]:
        memory["observed"] = current
        memory["changed_at"] = util.iso(now)


def _all_synced(folders):
    return all(f["state"] in SYNCED_STATES and not f["need_bytes"] for f in folders)


def _seconds_since(iso_time, now):
    moment = util.parse_time(iso_time)
    return (now - moment).total_seconds() if moment else None


def reason_to_archive(memory, view, now):
    """Grund für ein neues Archiv oder None (siehe Modulbeschreibung)."""
    folders = view.get("folders") or []
    if not view.get("paired") or not folders or not _all_synced(folders):
        return None
    if not any(f["global_files"] for f in folders):
        return None
    since_last = _seconds_since(memory["last_archive"], now)
    changed = any(memory["archived"].get(f["id"]) != f["sequence"] for f in folders)
    if changed:
        quiet = _seconds_since(memory["changed_at"], now)
        if quiet is not None and quiet < QUIET_SECONDS:
            return None
        if since_last is not None and since_last < MIN_INTERVAL_SECONDS:
            return None
        return "neue oder geänderte Dateien"
    contact = now if view.get("connected") else util.parse_time(view.get("last_seen"))
    last = util.parse_time(memory["last_archive"])
    if last and contact and contact > last and since_last >= HEARTBEAT_SECONDS:
        return "täglicher Stand, nichts geändert"
    return None


def create_archive(client_name, folders, template, clients, now):
    """Eingang eines Clients als Archiv ins Repo schreiben (Aufrufer hält ``repo.write_lock``); liefert den Namen."""
    base = syncthing.inbox(client_name)
    dirs = sorted(os.path.basename(f["path"]) for f in folders if os.path.isdir(f["path"]))
    if not dirs:
        raise RuntimeError("Eingang ist leer.")
    names = [a["name"] for a in repo.archives(template=template, clients=clients)]
    counter = naming.counter_for(template, client_name, names, clients)
    name = naming.unique_name(template, client_name, now, set(names), counter=counter)
    excludes = [arg for pattern in EXCLUDES for arg in ("--exclude", pattern)]
    comment = "Syncthing: " + ", ".join(f["label"] for f in folders)
    cmd = ["su-exec", util.BORG_USER, "borg", "create", "--lock-wait", repo.LOCK_WAIT, "--compression", COMPRESSION,
           "--comment", comment, *excludes, f"{repo.REPO}::{name}", *dirs]
    r = subprocess.run(cmd, cwd=base, capture_output=True, text=True, env={**os.environ, **util.borg_env()},
                       timeout=24 * 3600)
    if r.returncode not in (0, 1):
        raise RuntimeError(f"borg create: {repo.short_error(r)}")
    return name


class Inbox:
    """Hintergrund-Thread: Syncthing steuern, Zustand für die Oberfläche sammeln, Eingänge sichern."""

    def __init__(self, st, template_fn, client_names_fn, on_change, repo_turn, disk_lock):
        self.store = st
        self.template = template_fn
        self.client_names = client_names_fn
        self.on_change = on_change
        self.repo_turn = repo_turn
        self.disk_lock = disk_lock
        self.syncthing = syncthing.Syncthing()
        self.views = {}
        self.pending = []
        self.error = None
        self.archiving = None
        self.mirrored = False
        self.wake = threading.Event()

    def clients(self):
        """Alle Syncthing-Clients."""
        return [c for c in self.store.clients() if store.is_sync(c)]

    def start(self, stopping):
        """Hintergrund-Thread starten; endet mit ``stopping``."""
        threading.Thread(target=self._loop, args=(stopping,), daemon=True, name="inbox").start()

    def _loop(self, stopping):
        while not stopping.is_set():
            if self.disk_lock.acquire(blocking=False):
                try:
                    self.tick()
                except Exception as e:
                    self._fail(e)
                finally:
                    self.disk_lock.release()
            self.wake.wait(TICK_SECONDS)
            self.wake.clear()
        self.syncthing.stop()

    def _fail(self, error):
        message = str(error)
        if message != self.error:
            util.log.warning(f"Syncthing-Eingang: {message}")
            self.error = message
            self.on_change()

    def tick(self):
        """Ein Durchlauf: Syncthing starten oder stoppen, abgleichen, Zustand lesen, fällige Eingänge sichern."""
        clients = self.clients()
        if not clients or not util.is_mounted() or not repo.exists():
            self.syncthing.stop()
            self.views, self.pending, self.error = {}, [], None
            return
        self.syncthing.start()
        if not self.syncthing.wait_ready():
            raise syncthing.SyncthingError("Syncthing antwortet nicht.")
        if not self.mirrored:
            store.mirror()
            self.mirrored = True
        self.syncthing.reconcile(clients, store.display_name)
        self.views = self.syncthing.status(clients)
        self.pending = self.syncthing.pending_devices()
        self.error = None
        self._archive_due(clients)

    def _archive_due(self, clients):
        now = util.now()
        memories = util.read_json(state_file(), {})
        due = []
        for client in clients:
            memory = _memory_of(memories, client["name"])
            view = self.views.get(client["name"]) or {}
            observe(memory, view, now)
            reason = reason_to_archive(memory, view, now)
            if reason:
                due.append((client, view, reason))
        util.write_json(state_file(), memories)
        for client, view, reason in due:
            self._archive(client, view, reason)

    def _archive(self, client, view, reason):
        name = client["name"]
        folders = view["folders"]
        self.archiving = {"client": name, "since": util.iso(util.now())}
        self.on_change()
        try:
            with self.repo_turn():
                when = util.now()
                archive = create_archive(name, folders, self.template(), self.client_names(), when)
        finally:
            self.archiving = None
        repo.invalidate()
        memories = util.read_json(state_file(), {})
        memory = _memory_of(memories, name)
        memory["archived"] = {f["id"]: f["sequence"] for f in folders}
        memory["last_archive"] = util.iso(when)
        util.write_json(state_file(), memories)
        util.log.info(f"[{name}] Syncthing-Eingang gesichert ({reason}): {archive}")
        self.on_change()

    def stop(self):
        """Syncthing beenden (zum Aushängen oder Formatieren der Platte)."""
        self.syncthing.stop()

    def view(self):
        """Zustand für Oberfläche und MQTT: Server-ID, gemeldete Geräte, Zustand je Client."""
        ready = self.syncthing.ready.is_set()
        return {"running": self.syncthing.running, "device_id": self.syncthing.device_id() if ready else None,
                "pending": self.pending, "clients": self.views, "archiving": self.archiving, "error": self.error,
                "last": _last_archives()}


def _last_archives():
    memories = util.read_json(state_file(), {}) if util.is_mounted() else {}
    return {name: m.get("last_archive") for name, m in memories.items()}

