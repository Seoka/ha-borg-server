# SPDX-License-Identifier: GPL-3.0-or-later
"""Shellys ins gemeinsame Repo sichern, eine nach der anderen, nie mehrere gleichzeitig.

* Stufe 1, jeden Tag ab dem Beginn des Zeitfensters des Shellys (``store.shelly_window``), ohne Neustart:
  Einstellungen, Skripte, Zeitpläne, Webhooks und KVS als JSON-Dateien (``shelly.configuration``).
* Stufe 2, nur in diesem Zeitfenster, nur bei Shellys mit Backup-Funktion
  und nur, wenn sich ``cfg_rev`` seit der letzten Vollsicherung geändert hat: Backup anfordern, neu
  starten, warten, ``backup.zip`` (AES, Schlüssel nur im Tresor der App) holen, entpackt unter ``backup/`` ablegen
  und den Shelly noch einmal neu starten, damit er die ZIP nicht mehr anbietet. Neu gestartet wird nur,
  wenn der Client es erlaubt und seine Bedingungen passen (``shelly.busy_reason``), höchstens
  ``MAX_REBOOTS_PER_NIGHT`` Versuche je Nacht; sonst später im Fenster oder in der nächsten Nacht, nie tagsüber.

Jedes Archiv enthält die JSON-Dateien und das zuletzt geholte volle Backup entpackt (so dedupliziert
borg besser), so lässt sich jeder Stand vollständig zurückspielen; ``pack_backup`` baut daraus wieder
die ZIP für den Shelly. Was gesichert ist und wo Stufe 2 gerade steht, liegt auf der Platte (``.borgsrv/shelly.json``); nach einem Neustart der App geht es dort weiter.
Nicht erreichbare Shellys werden übersprungen, als Fehler gezeigt und alle ``RETRY_MINUTES`` erneut versucht.

Vor dem ersten Neustart eines Durchlaufs löst die App in Home Assistant das Ereignis ``RESTART_EVENT`` mit
``phase: beginnt`` aus, wenn der Shelly wieder läuft (auch nach einem Fehler) eines mit ``phase: fertig``.
So kann eine Automation zum Beispiel Lichter merken und danach wieder so schalten wie vorher.
"""

import datetime as dt
import io
import json
import os
import shutil
import subprocess
import threading
import zipfile

from . import repo, shelly, store, supervisor, util, vault

MAX_REBOOTS_PER_NIGHT = 2
KEYS_SECRET = "shelly_backup_keys.json"
RETRY_MINUTES = int(os.environ.get("SHELLY_RETRY_MINUTES", "30"))
TICK_SECONDS = int(os.environ.get("SHELLY_TICK_SECONDS", "60"))
REBOOT_TIMEOUT_SECONDS = int(os.environ.get("SHELLY_REBOOT_TIMEOUT_SECONDS", "300"))
POLL_SECONDS = float(os.environ.get("SHELLY_POLL_SECONDS", "5"))
RESTART_TOLERANCE_SECONDS = 2
COMPRESSION = "auto,zstd,3"
ARCHIVE_PARTS = ("json", "backup", "backup-info.json")
BACKUP_DIR = "backup"
MAX_BACKUP_BYTES = 64 * 2**20
AES_METHOD = 99
MANIFEST = "manifest.json"
RESTART_EVENT = "borg_server_shelly_neustart"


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


def _minutes(clock):
    hour, minute = (int(x) for x in clock.split(":"))
    return hour * 60 + minute


def window_start(now, window):
    """Letzter Beginn des Zeitfensters ``window`` (von, bis als „HH:MM“) bis ``now``."""
    hour, minute = divmod(_minutes(window[0]), 60)
    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return start if start <= now else start - dt.timedelta(days=1)


def window_length(window):
    """Dauer des Zeitfensters; „bis“ vor „von“ heißt: über Mitternacht."""
    return dt.timedelta(minutes=(_minutes(window[1]) - _minutes(window[0])) % (24 * 60))


def in_night(now, window):
    """Liegt ``now`` im Zeitfenster, in dem neu gestartet werden darf?"""
    return now - window_start(now, window) < window_length(window)


def _minutes_since(iso_time, now):
    moment = util.parse_time(iso_time)
    return (now - moment).total_seconds() / 60 if moment else None


def _before(iso_time, moment):
    parsed = util.parse_time(iso_time)
    return parsed is None or parsed < moment


def reason_to_run(memory, now, window, just_started=False):
    """Grund für einen Durchlauf dieser Shelly jetzt, oder None (siehe Modulbeschreibung).

    ``just_started``: erster Durchlauf nach dem Start der App; eine unterbrochene Vollsicherung geht dann sofort weiter.
    """
    since_attempt = _minutes_since(memory.get("attempt_at"), now)
    retry_allowed = since_attempt is None or since_attempt >= RETRY_MINUTES
    night = in_night(now, window)
    if memory.get("pending") and night and (retry_allowed or just_started):
        return "Vollsicherung fortsetzen"
    if memory.get("zip_not_archived") and (retry_allowed or just_started):
        return "volles Backup noch nicht archiviert"
    if memory.get("error") and not retry_allowed:
        return None
    if _before(memory.get("archived_at"), window_start(now, window)):
        return "täglicher Stand"
    if memory.get("error"):
        return "erneuter Versuch"
    if night and memory.get("clear_device") and retry_allowed:
        return "Backup vom Shelly entfernen"
    if night and memory.get("try_again") and retry_allowed:
        return "Vollsicherung nachholen"
    return None


def _restarted(status, uptime_before, asked_at):
    if uptime_before is None or asked_at is None:
        return False
    expected = uptime_before + (util.now() - asked_at).total_seconds()
    return (status.get("uptime") or 0) < expected - RESTART_TOLERANCE_SECONDS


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


def _remove_if_exists(path):
    if os.path.exists(path):
        os.unlink(path)


def _remember_key(client, key):
    keys = vault.read_json(KEYS_SECRET, {})
    if key:
        keys[client] = key
    elif keys.pop(client, None) is None:
        return
    vault.write_json(KEYS_SECRET, keys)


def _pending_key(client, pending):
    return vault.read_json(KEYS_SECRET, {}).get(client) or pending.get("key")


def unpack_backup(data, target, key=None):
    """ZIP des Shellys (mit ``key`` AES-verschlüsselt) nach ``target`` entpacken, ersetzt den alten Stand.

    Liefert [Name, Packart] je Eintrag; die Liste braucht ``pack_backup``, um die ZIP wieder zu bauen.
    """
    try:
        infos = zipfile.ZipFile(io.BytesIO(data)).infolist()
    except zipfile.BadZipFile as e:
        raise shelly.ShellyError("backup.zip ist keine gültige ZIP") from e
    if sum(i.file_size for i in infos) > MAX_BACKUP_BYTES:
        raise shelly.ShellyError("backup.zip ist entpackt unerwartet groß")
    fresh = target + ".neu"
    shutil.rmtree(fresh, ignore_errors=True)
    os.makedirs(fresh)
    packed = target + ".zip"
    with open(os.open(packed, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
        f.write(data)
    try:
        r = subprocess.run([util.SEVENZIP, "x", "-bd", "-y", "-snl", f"-p{key or ''}", f"-o{fresh}", packed],
                           capture_output=True, text=True, timeout=300)
    finally:
        os.unlink(packed)
    if r.returncode != 0:
        shutil.rmtree(fresh, ignore_errors=True)
        raise shelly.ShellyError("backup.zip ließ sich nicht entpacken")
    shutil.rmtree(target, ignore_errors=True)
    os.rename(fresh, target)
    return [[i.filename, zipfile.ZIP_STORED if i.compress_type == AES_METHOD else i.compress_type] for i in infos]


def _unencrypted_manifest(path):
    with open(path, encoding="utf-8") as f:
        manifest = json.load(f)
    manifest["encrypt"] = False
    return json.dumps(manifest, separators=(",", ":"))


def pack_backup(source, entries, out_path):
    """Aus dem entpackten Backup (``source``) wieder eine unverschlüsselte ZIP für den Shelly bauen.

    Reihenfolge und Packart wie geliefert; im Manifest steht dann ``encrypt: false``.
    """
    known = {name for name, _method in entries}
    extra = sorted(os.path.relpath(os.path.join(root, f), source).replace(os.sep, "/")
                   for root, _dirs, files in os.walk(source) for f in files)
    order = list(entries) + [[name, zipfile.ZIP_DEFLATED] for name in extra if name not in known]
    with zipfile.ZipFile(out_path, "w") as archive:
        for name, method in order:
            path = os.path.join(source, *name.split("/"))
            if name.endswith("/"):
                archive.writestr(zipfile.ZipInfo(name), b"")
            elif name == MANIFEST and os.path.isfile(path):
                archive.writestr(name, _unencrypted_manifest(path), compress_type=method)
            elif os.path.isfile(path):
                archive.write(path, name, compress_type=method)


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
        self.restart_announced = None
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
        """Stufe 1 dieser Shelly sofort sichern (Stufe 2 nur, wenn gerade ihr Zeitfenster ist)."""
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
        for client in clients:
            if self.stopping.is_set():
                return
            window = store.shelly_window(client)
            memory = self.memories.setdefault(client["name"], {})
            by_hand = client["name"] in self.requested
            self.requested.discard(client["name"])
            reason = "von Hand" if by_hand else reason_to_run(memory, util.now(), window, self.just_started)
            if reason:
                self._run(client, memory, window, reason, by_hand)
        self.just_started = False

    def _save(self):
        util.write_json(state_file(), self.memories)

    def _run(self, client, memory, window, reason, by_hand):
        name = client["name"]
        now = util.now()
        self.running = name
        self.on_change()
        try:
            self._back_up(client, memory, now, window, reason, by_hand)
        finally:
            self.running = None
            self._save()
            self.on_change()

    def _back_up(self, client, memory, now, window, reason, by_hand):
        name, address = client["name"], store.shelly_endpoint(client)
        memory["attempt_at"] = util.iso(now)
        try:
            files = shelly.configuration(address)
            status = shelly.system_status(address)
        except shelly.Unreachable as e:
            self._fail(name, memory, now, str(e), detail=f"{address}: {e.detail}")
            return
        except shelly.ShellyError as e:
            self._fail(name, memory, now, f"Abfrage fehlgeschlagen: {e}")
            return
        info = files["device-info.json"]
        memory.update(model=info.get("model"), firmware=info.get("ver"), supported=shelly.supports_backup(status),
                      cfg_rev=status.get("cfg_rev"))
        path = work_dir(name)
        os.makedirs(path, exist_ok=True)
        _write_files(path, files)
        full_error = None
        if memory["supported"] and (in_night(now, window) or memory.get("pending")):
            self.restart_announced = None
            finished = False
            try:
                self._full_backup(client, memory, status, now, window)
                finished = True
            except shelly.ShellyError as e:
                full_error = f"Vollsicherung: {e}"
            finally:
                self._announce_restart_done(client, finished)
        if self.stopping.is_set():
            return
        if by_hand or memory.get("zip_not_archived") or _before(memory.get("archived_at"), window_start(now, window)):
            self._archive(name, memory, reason, info, address)
        if full_error:
            self._fail(name, memory, now, full_error)
        else:
            memory.pop("error", None)
            memory.pop("error_since", None)

    def _fail(self, name, memory, now, message, detail=None):
        if memory.get("error") != message:
            util.log.warning(f"[{name}] {message}" + (f" ({detail})" if detail else ""))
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

    def _full_backup(self, client, memory, status, now, window):
        address = store.shelly_endpoint(client)
        pending = memory.get("pending")
        backup = status.get("backup") or {}
        if pending and _new_backup(backup, pending):
            self._fetch(client, memory, backup, _pending_key(client["name"], pending))
            self._clear_device(client, memory, status)
            return
        if not in_night(now, window):
            return
        if not pending and (memory.get("clear_device") or backup.get("created")):
            memory["clear_device"] = True
            self._clear_device(client, memory, status)
            if memory.get("clear_device"):
                return
            status = shelly.system_status(address)
            backup = status.get("backup") or {}
        has_backup = os.path.isdir(os.path.join(work_dir(client["name"]), BACKUP_DIR))
        if not pending and has_backup and (memory.get("full") or {}).get("cfg_rev") == status.get("cfg_rev"):
            memory.pop("waiting", None)
            memory.pop("try_again", None)
            return
        refusal, try_again = self._reboot_refusal(client, memory, now, window)
        if refusal:
            memory.update(waiting=refusal, try_again=try_again)
            return
        memory["pending"] = {"previous_created": backup.get("created"), "uptime": status.get("uptime"),
                             "since": util.iso(now)}
        memory["reboots"] = {"night": util.iso(window_start(now, window)),
                             "count": self._reboots_tonight(memory, now, window) + 1}
        self._save()
        _remember_key(client["name"], shelly.create_backup(address).get("key"))
        self._reboot(client, "Vollsicherung")
        util.log.info(f"[{client['name']}] Shelly startet für die Vollsicherung neu ({address}).")
        self._fetch(client, memory, self._wait_for_new_backup(address, memory["pending"]),
                    _pending_key(client["name"], memory["pending"]))
        self._clear_device(client, memory, shelly.system_status(address))

    @staticmethod
    def _reboots_tonight(memory, now, window):
        reboots = memory.get("reboots") or {}
        return reboots.get("count", 0) if reboots.get("night") == util.iso(window_start(now, window)) else 0

    def _reboot_refusal(self, client, memory, now, window):
        if not store.shelly_options(client)["reboot_allowed"]:
            return "Neustart für diesen Shelly ausgeschaltet, keine Vollsicherung", False
        if self._reboots_tonight(memory, now, window) >= MAX_REBOOTS_PER_NIGHT:
            return "Vollsicherung heute Nacht schon zweimal versucht, nächste Nacht wieder", False
        busy = self._busy(client)
        return (f"Neustart verschoben: {busy}", True) if busy else (None, False)

    @staticmethod
    def _busy(client):
        options = store.shelly_options(client)
        only_when_off = options["reboot_only_when_off"]
        return shelly.busy_reason(shelly.device_status(store.shelly_endpoint(client)), only_when_off,
                                  None if only_when_off else options["reboot_max_watts"])

    def _clear_device(self, client, memory, status):
        if not store.shelly_options(client)["reboot_allowed"]:
            memory["waiting"] = "Der Shelly bietet noch ein altes volles Backup an (Neustart ausgeschaltet)"
            memory.pop("clear_device", None)
            return
        busy = self._busy(client)
        if busy:
            memory.update(clear_device=True, try_again=True,
                          waiting=f"Backup liegt noch verschlüsselt auf dem Shelly, Neustart zum Entfernen verschoben: {busy}")
            return
        memory["clear_device"] = True
        self._save()
        self._reboot(client, "Backup vom Shelly entfernen")
        util.log.info(f"[{client['name']}] Shelly startet neu, damit er das Backup nicht mehr anbietet.")
        self._wait_until_cleared(store.shelly_endpoint(client), status.get("uptime"), util.now())
        memory.pop("clear_device", None)
        memory.pop("waiting", None)
        memory.pop("try_again", None)

    def _reboot(self, client, why):
        if not self.restart_announced:
            self.restart_announced = why
            self._fire_restart_event(client, "beginnt", grund=why)
        shelly.reboot(store.shelly_endpoint(client))

    def _announce_restart_done(self, client, finished):
        if self.restart_announced:
            self._fire_restart_event(client, "fertig", grund=self.restart_announced, erfolgreich=finished)
        self.restart_announced = None

    @staticmethod
    def _fire_restart_event(client, phase, **details):
        data = {"shelly": client["name"].removeprefix(store.SHELLY_PREFIX), "client": client["name"],
                "adresse": store.shelly_endpoint(client), "phase": phase, **details}
        if not supervisor.fire_event(RESTART_EVENT, data):
            util.log.info(f"[{client['name']}] Ereignis „{phase}“ konnte nicht an Home Assistant gehen.")

    def _wait_until_cleared(self, address, uptime_before, asked_at):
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
            rebooted = rebooted or _restarted(status, uptime_before, asked_at)
            if rebooted and not (status.get("backup") or {}).get("created"):
                return
        raise shelly.ShellyError(f"Shelly bietet nach {REBOOT_TIMEOUT_SECONDS // 60} min noch das Backup an")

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
            rebooted = rebooted or _restarted(status, pending.get("uptime"), util.parse_time(pending.get("since")))
            backup = status.get("backup") or {}
            if _new_backup(backup, pending):
                return backup
            if rebooted and "error" in backup:
                raise shelly.ShellyError("der Shelly meldet einen Fehler beim Bauen des Backups")
        raise shelly.ShellyError(f"nach {REBOOT_TIMEOUT_SECONDS // 60} min kein neues Backup")

    def _fetch(self, client, memory, backup, key):
        address, name = store.shelly_endpoint(client), client["name"]
        data = shelly.download_backup(address)
        if not data:
            raise shelly.ShellyError("backup.zip fehlt")
        cfg_rev = shelly.system_status(address).get("cfg_rev")
        path = work_dir(name)
        entries = unpack_backup(data, os.path.join(path, BACKUP_DIR), key)
        _remove_if_exists(os.path.join(path, "backup.zip"))
        full = {"cfg_rev": cfg_rev, "created": backup.get("created"), "fetched_at": util.iso(util.now()),
                "model": memory.get("model"), "firmware": memory.get("firmware"), "zip_bytes": len(data)}
        util.write_json(os.path.join(path, "backup-info.json"), {**full, "zip_entries": entries})
        memory.update(full=full, cfg_rev=cfg_rev, zip_not_archived=True, clear_device=True)
        memory.pop("pending", None)
        memory.pop("waiting", None)
        memory.pop("try_again", None)
        _remember_key(name, None)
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
