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

Backups von WhatsApp, Signal und Threema legt die App entschlüsselt ab, wenn beim Client der Schlüssel dazu
hinterlegt und der Schalter „vor dem Speichern entschlüsseln“ an ist (``whatsapp``, ``signalbackup``,
``threemabackup``). Der Eingang bleibt dabei unverändert; was sich nicht entschlüsseln lässt, kommt
verschlüsselt ins Archiv und wird gemeldet.

Name nach dem Schema der App, Aufbewahrung wie bei allen Clients in der Wartung.
Welche Ordnerstände schon gesichert sind, steht auf der Platte (``.borgsrv/inbox.json``).
"""

import os
import shutil
import threading

from ... import repo, store, util
from ...i18n import tr
from . import messengerkeys, signalbackup, syncthing, threemabackup, whatsapp

QUIET_SECONDS = int(os.environ.get("INBOX_QUIET_SECONDS", "300"))
MIN_INTERVAL_SECONDS = int(os.environ.get("INBOX_MIN_INTERVAL_SECONDS", "3600"))
HEARTBEAT_SECONDS = 24 * 3600
TICK_SECONDS = int(os.environ.get("INBOX_TICK_SECONDS", "30"))
KIND = "sync"
STAGING = "entschluesselt"
MESSENGERS = {"whatsapp": whatsapp, "signal": signalbackup, "threema": threemabackup}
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
        return tr("neue oder geänderte Dateien")
    contact = now if view.get("connected") else util.parse_time(view.get("last_seen"))
    last = util.parse_time(memory["last_archive"])
    if last and contact and contact > last and since_last >= HEARTBEAT_SECONDS:
        return tr("täglicher Stand, nichts geändert")
    return None


def create_archive(core, client, folders, now):
    """Eingang eines Clients als Archiv ins Repo schreiben (Aufrufer hält ``core.repo_turn``).

    Ergebnis: (Name des Archivs, Hinweise zu Messenger-Backups, die verschlüsselt bleiben).
    """
    client_name = client["name"]
    base = syncthing.inbox(client_name)
    dirs = sorted(os.path.basename(f["path"]) for f in folders if os.path.isdir(f["path"]))
    if not dirs:
        raise RuntimeError(tr("Eingang ist leer."))
    comment = "Syncthing: " + ", ".join(f["label"] for f in folders)
    active = [(messengerkeys.active_keys(client, messenger), module) for messenger, module in MESSENGERS.items()]
    if not any(keys for keys, _ in active):
        return core.create_archive(client_name, base, dirs, comment, now, excludes=EXCLUDES, timeout=24 * 3600), []
    staging = core.work_dir(STAGING)
    _empty(staging)
    try:
        decrypted, replaced, notes = [], [], []
        for keys, module in active:
            if not keys:
                continue
            for total, part in zip((decrypted, replaced, notes),
                                   module.decrypt_inbox(client_name, base, dirs, staging, keys), strict=True):
                total += part
        _hand_to_borg(staging)
        paths = dirs + [f"{staging}/./{rel}" for rel in decrypted]
        excludes = (*EXCLUDES, *(f"pf:{rel}" for rel in replaced))
        return core.create_archive(client_name, base, paths, comment, now, excludes=excludes, timeout=24 * 3600), notes
    finally:
        _empty(staging)


def _empty(directory):
    for name in os.listdir(directory):
        path = os.path.join(directory, name)
        shutil.rmtree(path) if os.path.isdir(path) else os.unlink(path)


def _hand_to_borg(root):
    for directory, _, names in os.walk(root):
        os.chown(directory, *repo.borg_ids())
        for name in names:
            os.chown(os.path.join(directory, name), *repo.borg_ids())


class Inbox:
    """Hintergrund-Thread: Syncthing steuern, Zustand für die Oberfläche sammeln, Eingänge sichern."""

    def __init__(self, core):
        self.core = core
        self.syncthing = syncthing.Syncthing()
        self.views = {}
        self.pending = []
        self.error = None
        self.archiving = None
        self.mirrored = False
        self.wake = threading.Event()

    def clients(self):
        """Alle Syncthing-Clients."""
        return self.core.clients(KIND)

    def start(self, stopping):
        """Hintergrund-Thread starten; endet mit ``stopping``."""
        threading.Thread(target=self._loop, args=(stopping,), daemon=True, name="inbox").start()

    def _loop(self, stopping):
        while not stopping.is_set():
            if self.core.disk_lock.acquire(blocking=False):
                try:
                    self.tick()
                except Exception as e:
                    self._fail(e)
                finally:
                    self.core.disk_lock.release()
            self.wake.wait(TICK_SECONDS)
            self.wake.clear()
        self.syncthing.stop()

    def _fail(self, error):
        message = str(error)
        if message != self.error:
            util.log.warning(f"Syncthing-Eingang: {message}")
            self.error = message
            self.core.changed()

    def tick(self):
        """Ein Durchlauf: Syncthing starten oder stoppen, abgleichen, Zustand lesen, fällige Eingänge sichern."""
        clients = self.clients()
        if not clients or not self.core.ready():
            self.syncthing.stop()
            self.views, self.pending, self.error = {}, [], None
            return
        self.syncthing.start()
        if not self.syncthing.wait_ready():
            raise syncthing.SyncthingError(tr("Syncthing antwortet nicht."))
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
        self.core.changed()
        try:
            with self.core.repo_turn():
                when = util.now()
                archive, notes = create_archive(self.core, client, folders, when)
        finally:
            self.archiving = None
        self.core.archives_changed()
        memories = util.read_json(state_file(), {})
        memory = _memory_of(memories, name)
        memory["archived"] = {f["id"]: f["sequence"] for f in folders}
        memory["last_archive"] = util.iso(when)
        memory["decrypt_notes"] = notes
        util.write_json(state_file(), memories)
        util.log.info(f"[{name}] Syncthing-Eingang gesichert ({reason}): {archive}")
        self.core.changed()

    def stop(self):
        """Syncthing beenden (zum Aushängen oder Formatieren der Platte)."""
        self.syncthing.stop()

    def view(self):
        """Zustand für Oberfläche und MQTT: Server-ID, gemeldete Geräte, Zustand je Client."""
        ready = self.syncthing.ready.is_set()
        return {"running": self.syncthing.running, "device_id": self.syncthing.device_id() if ready else None,
                "pending": self.pending, "clients": self.views, "archiving": self.archiving, "error": self.error,
                "last": _from_memories("last_archive"), "decrypt_notes": _from_memories("decrypt_notes")}


def _from_memories(field):
    memories = util.read_json(state_file(), {}) if util.is_mounted() else {}
    return {name: m.get(field) for name, m in memories.items()}

