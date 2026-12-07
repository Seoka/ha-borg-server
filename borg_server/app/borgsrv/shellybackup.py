# SPDX-License-Identifier: GPL-3.0-or-later
"""Shellys ins gemeinsame Repo sichern, eine nach der anderen, nie mehrere gleichzeitig.

* Stufe 1, jeden Tag ab der Uhrzeit aus den Einstellungen, ohne Neustart: Einstellungen, Skripte,
  Zeitpläne, Webhooks und KVS als JSON-Dateien (``shelly.configuration``).
* Stufe 2, nur im Nachtfenster (``NIGHT_HOURS`` ab dieser Uhrzeit), nur bei Shellys mit Backup-Funktion
  und nur, wenn sich ``cfg_rev`` seit der letzten Vollsicherung geändert hat: Backup anfordern, neu
  starten, warten, ``backup.zip`` holen. Neu gestartet wird nur, wenn der Client es erlaubt und an der
  Shelly nichts läuft (``shelly.busy_reason``), höchstens ``MAX_REBOOTS_PER_NIGHT``-mal je Nacht;
  sonst später im Fenster oder in der nächsten Nacht, nie tagsüber.

Jedes Archiv enthält die JSON-Dateien und die zuletzt geholte ZIP (dedupliziert, kostet also keinen
Platz), so lässt sich jeder Stand vollständig zurückspielen. Was gesichert ist und wo Stufe 2 gerade
steht, liegt auf der Platte (``.borgsrv/shelly.json``); nach einem Neustart der App geht es dort weiter.
Nicht erreichbare Shellys werden übersprungen, als Fehler gezeigt und alle ``RETRY_MINUTES`` erneut versucht.
"""

import datetime as dt
import json
import os
import shutil
import subprocess
import threading

from . import repo, shelly, store, util

DEFAULT_TIME = "03:30"
NIGHT_HOURS = 3
MAX_REBOOTS_PER_NIGHT = 2
RETRY_MINUTES = int(os.environ.get("SHELLY_RETRY_MINUTES", "30"))
TICK_SECONDS = int(os.environ.get("SHELLY_TICK_SECONDS", "60"))
REBOOT_TIMEOUT_SECONDS = int(os.environ.get("SHELLY_REBOOT_TIMEOUT_SECONDS", "300"))
POLL_SECONDS = float(os.environ.get("SHELLY_POLL_SECONDS", "5"))
COMPRESSION = "auto,zstd,3"
ARCHIVE_PARTS = ("json", "backup.zip", "backup-info.json")


def state_file():
    """Gesicherte ``cfg_rev``, Fehler und offene Vollsicherung je Shelly (auf der Platte, gehört zum Repo)."""
    return os.path.join(repo.WORK, "shelly.json")


def work_dir(client_name):
    """Ordner mit dem letzten Stand einer Shelly, aus dem das Archiv entsteht."""
    return os.path.join(repo.WORK, "shelly", client_name)


def remove_work_dir(client_name):
    """Letzten Stand einer entfernten Shelly löschen (ihre Archive bleiben); True, wenn es ihn gab."""
    path = work_dir(client_name)
    if not os.path.isdir(path):
        return False
    shutil.rmtree(path)
    return True


def window_start(now, at):
    """Letzter Beginn des Nachtfensters (Uhrzeit ``at`` „HH:MM“) bis ``now``."""
    hour, minute = (int(x) for x in at.split(":"))
    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return start if start <= now else start - dt.timedelta(days=1)


def in_night(now, at):
    """Liegt ``now`` im Nachtfenster, in dem neu gestartet werden darf?"""
    return now - window_start(now, at) < dt.timedelta(hours=NIGHT_HOURS)


def _minutes_since(iso_time, now):
    moment = util.parse_time(iso_time)
    return (now - moment).total_seconds() / 60 if moment else None


def _before(iso_time, moment):
    parsed = util.parse_time(iso_time)
    return parsed is None or parsed < moment


def reason_to_run(memory, now, at, just_started=False):
    """Grund für einen Durchlauf dieser Shelly jetzt, oder None (siehe Modulbeschreibung).

    ``just_started``: erster Durchlauf nach dem Start der App; eine unterbrochene Vollsicherung geht dann sofort weiter.
    """
    since_attempt = _minutes_since(memory.get("attempt_at"), now)
    retry_allowed = since_attempt is None or since_attempt >= RETRY_MINUTES
    night = in_night(now, at)
    if memory.get("pending") and night and (retry_allowed or just_started):
        return "Vollsicherung fortsetzen"
    if memory.get("zip_not_archived") and (retry_allowed or just_started):
        return "volles Backup noch nicht archiviert"
    if memory.get("error") and not retry_allowed:
        return None
    if _before(memory.get("archived_at"), window_start(now, at)):
        return "täglicher Stand"
    if memory.get("error"):
        return "erneuter Versuch"
    if night and memory.get("try_again") and retry_allowed:
        return "Vollsicherung nachholen"
    return None


def _new_backup(backup, pending):
    created = backup.get("created")
    return bool(created) and created != pending.get("previous_created") and "error" not in backup


def _write_files(path, files):
    json_dir = os.path.join(path, "json")
    shutil.rmtree(json_dir, ignore_errors=True)
    for name, content in files.items():
        target = os.path.join(json_dir, name)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            f.write(content if isinstance(content, str) else json.dumps(content, indent=2, ensure_ascii=False,
                                                                        sort_keys=True) + "\n")


def _hand_to_borg(path):
    uid, gid = repo.borg_ids()
    for root, _dirs, files in os.walk(path):
        os.chown(root, uid, gid)
        os.chmod(root, 0o700)
        for name in files:
            os.chown(os.path.join(root, name), uid, gid)
            os.chmod(os.path.join(root, name), 0o600)


def create_archive(client_name, template, clients, now, comment):
    """Letzten Stand einer Shelly als Archiv ins Repo schreiben (Aufrufer hält ``repo.write_lock``)."""
    path = work_dir(client_name)
    parts = [p for p in ARCHIVE_PARTS if os.path.exists(os.path.join(path, p))]
    name = repo.new_archive_name(template, client_name, clients, now)
    cmd = ["su-exec", util.BORG_USER, "borg", "create", "--lock-wait", repo.LOCK_WAIT, "--compression", COMPRESSION,
           "--comment", comment, f"{repo.REPO}::{name}", *parts]
    r = subprocess.run(cmd, cwd=path, capture_output=True, text=True, env={**os.environ, **util.borg_env()},
                       timeout=3600)
    if r.returncode not in (0, 1):
        raise RuntimeError(f"borg create: {repo.short_error(r)}")
    return name


class Shellys:
    """Hintergrund-Thread: fällige Shellys nacheinander abfragen, voll sichern und archivieren."""

    def __init__(self, st, template_fn, client_names_fn, on_change, repo_turn, disk_lock):
        self.store = st
        self.template = template_fn
        self.client_names = client_names_fn
        self.on_change = on_change
        self.repo_turn = repo_turn
        self.disk_lock = disk_lock
        self.memories = {}
        self.running = None
        self.requested = set()
        self.just_started = True
        self.wake = threading.Event()
        self.stopping = threading.Event()

    def clients(self):
        """Alle Shelly-Clients."""
        return [c for c in self.store.clients() if store.is_shelly(c)]

    def start(self, stopping):
        """Hintergrund-Thread starten; endet mit ``stopping``."""
        self.stopping = stopping
        threading.Thread(target=self._loop, daemon=True, name="shelly").start()

    def request(self, client_name):
        """Stufe 1 dieser Shelly sofort sichern (Stufe 2 nur, wenn gerade Nachtfenster ist)."""
        self.requested.add(client_name)
        self.wake.set()

    def _loop(self):
        while not self.stopping.is_set():
            if self.disk_lock.acquire(blocking=False):
                try:
                    self.tick()
                except Exception as e:
                    util.log.warning(f"Shelly-Sicherung: {e}")
                finally:
                    self.disk_lock.release()
            self.wake.wait(TICK_SECONDS)
            self.wake.clear()

    def tick(self):
        """Ein Durchlauf: jede fällige Shelly nacheinander sichern."""
        clients = self.clients()
        if not clients or not util.is_mounted() or not repo.exists():
            return
        self.memories = util.read_json(state_file(), {})
        at = self.store.settings().get("shelly_time") or DEFAULT_TIME
        for client in clients:
            if self.stopping.is_set():
                return
            memory = self.memories.setdefault(client["name"], {})
            by_hand = client["name"] in self.requested
            self.requested.discard(client["name"])
            reason = "von Hand" if by_hand else reason_to_run(memory, util.now(), at, self.just_started)
            if reason:
                self._run(client, memory, at, reason, by_hand)
        self.just_started = False

    def _save(self):
        util.write_json(state_file(), self.memories)

    def _run(self, client, memory, at, reason, by_hand):
        name = client["name"]
        now = util.now()
        self.running = name
        self.on_change()
        try:
            self._back_up(client, memory, now, at, reason, by_hand)
        finally:
            self.running = None
            self._save()
            self.on_change()

    def _back_up(self, client, memory, now, at, reason, by_hand):
        name, address = client["name"], client["address"]
        memory["attempt_at"] = util.iso(now)
        try:
            files = shelly.configuration(address)
            status = shelly.system_status(address)
        except shelly.ShellyError as e:
            self._fail(name, memory, now, f"Shelly {address}: {e}")
            return
        info = files["device-info.json"]
        memory.update(model=info.get("model"), firmware=info.get("ver"), supported=shelly.supports_backup(status),
                      cfg_rev=status.get("cfg_rev"))
        path = work_dir(name)
        os.makedirs(path, exist_ok=True)
        _write_files(path, files)
        full_error = None
        if memory["supported"] and (in_night(now, at) or memory.get("pending")):
            try:
                self._full_backup(client, memory, status, now, at)
            except shelly.ShellyError as e:
                full_error = f"Vollsicherung: {e}"
        if self.stopping.is_set():
            return
        if by_hand or memory.get("zip_not_archived") or _before(memory.get("archived_at"), window_start(now, at)):
            self._archive(name, memory, reason, info, address)
        if full_error:
            self._fail(name, memory, now, full_error)
        else:
            memory.pop("error", None)
            memory.pop("error_since", None)

    def _fail(self, name, memory, now, message):
        if memory.get("error") != message:
            util.log.warning(f"[{name}] {message}")
        memory["error"] = message
        memory.setdefault("error_since", util.iso(now))

    def _archive(self, name, memory, reason, info, address):
        _hand_to_borg(work_dir(name))
        comment = f"Shelly {info.get('model') or ''} {address}, cfg_rev {memory.get('cfg_rev')}"
        with self.repo_turn():
            when = util.now()
            archive = create_archive(name, self.template(), self.client_names(), when, comment)
        repo.invalidate()
        memory["archived_at"] = util.iso(when)
        memory.pop("zip_not_archived", None)
        util.log.info(f"[{name}] Shelly gesichert ({reason}): {archive}")

    def _full_backup(self, client, memory, status, now, at):
        address = client["address"]
        pending = memory.get("pending")
        backup = status.get("backup") or {}
        if pending and _new_backup(backup, pending):
            self._fetch(client, memory, backup)
            return
        has_zip = os.path.exists(os.path.join(work_dir(client["name"]), "backup.zip"))
        if not pending and has_zip and (memory.get("full") or {}).get("cfg_rev") == status.get("cfg_rev"):
            memory.pop("waiting", None)
            memory.pop("try_again", None)
            return
        if not in_night(now, at):
            return
        refusal, try_again = self._reboot_refusal(client, memory, now, at)
        if refusal:
            memory.update(waiting=refusal, try_again=try_again)
            return
        memory["pending"] = {"previous_created": backup.get("created"), "uptime": status.get("uptime"),
                             "since": util.iso(now)}
        memory["reboots"] = {"night": util.iso(window_start(now, at)), "count": self._reboots_tonight(memory, now, at) + 1}
        self._save()
        shelly.create_backup(address)
        shelly.reboot(address)
        util.log.info(f"[{client['name']}] Shelly startet für die Vollsicherung neu ({address}).")
        self._fetch(client, memory, self._wait_for_new_backup(address, memory["pending"]))

    @staticmethod
    def _reboots_tonight(memory, now, at):
        reboots = memory.get("reboots") or {}
        return reboots.get("count", 0) if reboots.get("night") == util.iso(window_start(now, at)) else 0

    def _reboot_refusal(self, client, memory, now, at):
        if client.get("reboot_allowed") is False:
            return "Neustart für diese Shelly ausgeschaltet, keine Vollsicherung", False
        if self._reboots_tonight(memory, now, at) >= MAX_REBOOTS_PER_NIGHT:
            return "Vollsicherung heute Nacht schon zweimal versucht, nächste Nacht wieder", False
        busy = shelly.busy_reason(shelly.device_status(client["address"]))
        return (f"Neustart verschoben: {busy}", True) if busy else (None, False)

    def _wait_for_new_backup(self, address, pending):
        deadline = util.now() + dt.timedelta(seconds=REBOOT_TIMEOUT_SECONDS)
        rebooted = False
        while util.now() < deadline:
            if self.stopping.wait(POLL_SECONDS):
                raise shelly.ShellyError("App wird beendet, geht nach dem Start weiter")
            try:
                status = shelly.system_status(address)
            except shelly.ShellyError:
                rebooted = True
                continue
            rebooted = rebooted or (status.get("uptime") or 0) < (pending.get("uptime") or 0)
            backup = status.get("backup") or {}
            if _new_backup(backup, pending):
                return backup
            if rebooted and "error" in backup:
                raise shelly.ShellyError("die Shelly meldet einen Fehler beim Bauen des Backups")
        raise shelly.ShellyError(f"nach {REBOOT_TIMEOUT_SECONDS // 60} min kein neues Backup")

    def _fetch(self, client, memory, backup):
        address, name = client["address"], client["name"]
        data = shelly.download_backup(address)
        if not data:
            raise shelly.ShellyError("backup.zip fehlt")
        cfg_rev = shelly.system_status(address).get("cfg_rev")
        path = work_dir(name)
        with open(os.path.join(path, "backup.zip"), "wb") as f:
            f.write(data)
        full = {"cfg_rev": cfg_rev, "created": backup.get("created"), "fetched_at": util.iso(util.now()),
                "model": memory.get("model"), "firmware": memory.get("firmware")}
        util.write_json(os.path.join(path, "backup-info.json"), full)
        memory.update(full=full, cfg_rev=cfg_rev, zip_not_archived=True)
        memory.pop("pending", None)
        memory.pop("waiting", None)
        memory.pop("try_again", None)
        util.log.info(f"[{name}] Vollsicherung geholt ({len(data)} Bytes, cfg_rev {cfg_rev}).")

    def errors(self):
        """Fehler je Shelly-Client (für Zustand und MQTT)."""
        return {name: m["error"] for name, m in self._memories().items() if m.get("error")}

    def _memories(self):
        if self.memories or not util.is_mounted():
            return self.memories
        return util.read_json(state_file(), {})

    def view(self):
        """Zustand für die Oberfläche: läuft gerade, je Client Modell, Vollsicherung, Hinweise, Fehler."""
        memories = self._memories()
        out = {}
        for client in self.clients():
            m = memories.get(client["name"]) or {}
            out[client["name"]] = {
                "model": m.get("model"), "firmware": m.get("firmware"), "supported": m.get("supported"),
                "cfg_rev": m.get("cfg_rev"), "full": m.get("full"), "waiting": m.get("waiting"),
                "pending": bool(m.get("pending")), "error": m.get("error"), "error_since": m.get("error_since"),
                "attempt_at": m.get("attempt_at"),
            }
        return {"running": self.running, "clients": out}
