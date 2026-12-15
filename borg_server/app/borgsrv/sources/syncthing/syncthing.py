# SPDX-License-Identifier: GPL-3.0-or-later
"""Syncthing in der App: Geräte schicken ihre Dateien in einen Eingang auf der Platte.

Für Handys und Windows-Rechner, auf denen borg nicht bequem läuft. Syncthing läuft als
Benutzer borg, nur solange die Platte eingehängt ist und es mindestens einen Client der
Art „Syncthing“ gibt. Die App steuert es ausschließlich über die REST-API auf
127.0.0.1 (Schlüssel nur im Speicher). Keine Erkennung über das Internet, keine Relays,
kein NAT: Geräte verbinden sich direkt über den Port im LAN.

Jeder Syncthing-Client ist genau ein Gerät (Geräte-ID). Ordner, die ein gekoppeltes Gerät
anbietet, nimmt die App als „Nur empfangen“ an, Ziel
``<Platte>/eingang/<client>/<ordner>``. Was das Gerät löscht, verschwindet auch im
Eingang; die Archive (``inbox``) behalten es nach der Aufbewahrung.

Konfiguration und Zertifikat liegen in ``/data/syncthing``, der private Schlüssel im
Tresor; ``key.pem`` dort zeigt auf die entschlüsselte Datei im Arbeitsspeicher. Beides
wandert mit der Identität auf die Platte, die Geräte-ID bleibt also beim Umzug.
Datenbank im Ordner ``.borgsrv/syncthing`` auf der Platte.
"""

import ipaddress
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ... import util, vault
from ...i18n import tr

CONFIG_DIR = os.path.join(util.DATA_DIR, "syncthing")
KEY_SECRET = "syncthing/key.pem"
GUI_ADDRESS = os.environ.get("SYNCTHING_GUI", "127.0.0.1:8384")
CONTAINER_PORT = 22000
BINARY = os.environ.get("SYNCTHING_BINARY", "syncthing")
DEVICE_ID_RE = re.compile(r"^[A-Z2-7]{56}$")
FOLDER_DIR_RE = re.compile(r"[^\w .-]+\s*")
API_TIMEOUT = 20
READY_TIMEOUT = 60
OPTIONS = {
    "listenAddresses": [f"tcp://0.0.0.0:{CONTAINER_PORT}"],
    "globalAnnounceEnabled": False,
    "localAnnounceEnabled": False,
    "relaysEnabled": False,
    "natEnabled": False,
    "urAccepted": -1,
    "crashReportingEnabled": False,
    "autoUpgradeIntervalH": 0,
    "startBrowser": False,
}
INITIAL_CONFIG = f"""<configuration>
  <gui enabled="true" tls="false"><address>{GUI_ADDRESS}</address></gui>
  <options>
    <listenAddress>tcp://0.0.0.0:{CONTAINER_PORT}</listenAddress>
    <globalAnnounceEnabled>false</globalAnnounceEnabled>
    <localAnnounceEnabled>false</localAnnounceEnabled>
    <relaysEnabled>false</relaysEnabled>
    <natEnabled>false</natEnabled>
    <urAccepted>-1</urAccepted>
    <crashReportingEnabled>false</crashReportingEnabled>
    <autoUpgradeIntervalH>0</autoUpgradeIntervalH>
    <startBrowser>false</startBrowser>
  </options>
</configuration>
"""
FOLDER_DEFAULTS = {"type": "receiveonly", "fsWatcherEnabled": True, "rescanIntervalS": 3600,
                   "ignorePerms": True, "paused": False}
LOGGED_LEVELS = (" WRN ", " ERR ")


class SyncthingError(Exception):
    """Syncthing antwortet nicht oder lehnt eine Änderung ab."""


def data_dir():
    """Datenbank von Syncthing auf der Platte."""
    return os.path.join(util.MOUNT_POINT, ".borgsrv", "syncthing")


def inbox_root():
    """Eingang aller Syncthing-Clients auf der Platte."""
    return os.path.join(util.MOUNT_POINT, "eingang")


def inbox(client_name):
    """Eingang eines Syncthing-Clients."""
    return os.path.join(inbox_root(), client_name)


def normalized_device_id(text):
    """Geräte-ID in der Schreibweise von Syncthing (8 × 7 Zeichen mit Bindestrichen) oder ValueError."""
    raw = re.sub(r"[\s-]", "", str(text or "")).upper()
    if not DEVICE_ID_RE.match(raw):
        raise ValueError(tr("Geräte-ID: 56 Zeichen A–Z und 2–7, in Gruppen zu je 7 (wie in Syncthing angezeigt)."))
    return "-".join(raw[i:i + 7] for i in range(0, 56, 7))


def remove_inbox(client_name):
    """Eingang eines entfernten Clients löschen (die Archive bleiben)."""
    path = inbox(client_name)
    if os.path.isdir(path):
        shutil.rmtree(path)
        return True
    return False


def folder_dir_name(label, folder_id, taken):
    """Ordnername im Eingang: lesbarer Name des Geräts, eindeutig innerhalb des Clients."""
    base = FOLDER_DIR_RE.sub("_", (label or "").strip()).strip(" .") or FOLDER_DIR_RE.sub("_", folder_id)
    name, n = base[:60], 2
    while name in taken:
        name, n = f"{base[:56]}-{n}", n + 1
    return name


def _ensure_key():
    cert = os.path.join(CONFIG_DIR, "cert.pem")
    link = os.path.join(CONFIG_DIR, "key.pem")
    if vault.read(KEY_SECRET) is None or not os.path.exists(cert):
        _generate_key(cert)
    if os.path.islink(link) and os.readlink(link) == vault.runtime_path(KEY_SECRET):
        return
    if os.path.lexists(link):
        os.unlink(link)
    os.symlink(vault.runtime_path(KEY_SECRET), link)


def _generate_key(cert):
    os.makedirs(vault.SECRETS_DIR, exist_ok=True)
    work = tempfile.mkdtemp(dir=vault.SECRETS_DIR)
    try:
        util.run([BINARY, "generate", f"--home={work}"], check=True)
        with open(os.path.join(work, "key.pem"), "rb") as f:
            vault.write(KEY_SECRET, f.read())
        shutil.copyfile(os.path.join(work, "cert.pem"), cert + ".tmp")
        os.replace(cert + ".tmp", cert)
        util.log.info("Syncthing: neuer Schlüssel erzeugt (neue Geräte-ID).")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _let_borg_pass_through(path):
    util.run(["chgrp", util.BORG_USER, path])
    os.chmod(path, os.stat(path).st_mode | stat.S_IXGRP)


def _networks(client):
    parts = (client.get("allowed_from") or "").split(",")
    return [str(ipaddress.ip_network(p.strip(), strict=False)) for p in parts if p.strip()]


def wanted_device(client, title):
    """Gerätekonfiguration, die die App für einen Client vorgibt."""
    return {"deviceID": client["device_id"], "name": title, "addresses": ["dynamic"],
            "allowedNetworks": _networks(client), "autoAcceptFolders": False, "introducer": False,
            "paused": False}


def _differs(current, wanted):
    return any(current.get(k) != v for k, v in wanted.items())


class Syncthing:
    """Syncthing-Prozess der App und seine REST-API."""

    def __init__(self):
        self.proc = None
        self.wanted = False
        self.lock = threading.Lock()
        self.thread = None
        self.api_key = None
        self.ready = threading.Event()
        self._my_id = None
        self._warned_folders = set()

    @property
    def running(self):
        """Läuft der Prozess gerade?"""
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        """Prozess starten (falls nicht schon gewollt) und im Hintergrund beaufsichtigen."""
        with self.lock:
            if self.wanted:
                return
            self._prepare_dirs()
            self.api_key = secrets.token_urlsafe(32)
            self.ready.clear()
            self.wanted = True
            self.thread = threading.Thread(target=self._loop, daemon=True, name="syncthing")
            self.thread.start()

    def _prepare_dirs(self):
        for path in (CONFIG_DIR, data_dir(), inbox_root()):
            os.makedirs(path, exist_ok=True)
        config = os.path.join(CONFIG_DIR, "config.xml")
        if not os.path.exists(config):
            with open(config, "w", encoding="utf-8") as f:
                f.write(INITIAL_CONFIG)
        _ensure_key()
        for path in (CONFIG_DIR, data_dir(), inbox_root()):
            util.run(["chown", "-R", f"{util.BORG_USER}:{util.BORG_USER}", path])
        os.chmod(CONFIG_DIR, 0o700)
        _let_borg_pass_through(util.DATA_DIR)
        vault.hand_to(KEY_SECRET, util.BORG_USER)

    def _command(self):
        return ["su-exec", util.BORG_USER, BINARY, "serve", f"--config={CONFIG_DIR}", f"--data={data_dir()}",
                "--no-browser", "--no-restart", "--no-upgrade", f"--gui-address=http://{GUI_ADDRESS}"]

    def _environment(self):
        return {**os.environ, "STGUIAPIKEY": self.api_key, "HOME": CONFIG_DIR, "STNODEFAULTFOLDER": "1",
                "STNOUPGRADE": "1"}

    def _loop(self):
        backoff = 1
        while self.wanted:
            started = time.time()
            self.proc = subprocess.Popen(self._command(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, env=self._environment())
            util.log.info(f"Syncthing läuft (Container-Port {CONTAINER_PORT}).")
            for line in self.proc.stdout:
                if any(level in line for level in LOGGED_LEVELS):
                    util.log.warning("Syncthing: " + line.rstrip())
            self.proc.wait()
            self.ready.clear()
            if not self.wanted:
                break
            util.log.warning(f"Syncthing beendet (Code {self.proc.returncode}), starte neu.")
            backoff = 1 if time.time() - started > 60 else min(backoff * 2, 60)
            time.sleep(backoff)

    def stop(self):
        """Prozess beenden (die Daten bleiben)."""
        with self.lock:
            self.wanted = False
            self.ready.clear()
            if self.running:
                self.proc.terminate()
                try:
                    self.proc.wait(15)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            if self.thread:
                self.thread.join(20)
                util.log.info("Syncthing gestoppt.")
            self.proc = None
            self.thread = None

    def api(self, method, path, body=None, raw=False):
        """REST-Aufruf an Syncthing; liefert JSON (oder Bytes mit ``raw``)."""
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"http://{GUI_ADDRESS}/{path}", data=data, method=method,
                                         headers={"X-API-Key": self.api_key or "",
                                                  "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=API_TIMEOUT) as response:
                content = response.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace").strip()[:200]
            raise SyncthingError(f"{method} {path}: {e.code} {detail}") from e
        except (urllib.error.URLError, OSError) as e:
            raise SyncthingError(f"{method} {path}: {e}") from e
        if raw:
            return content
        return json.loads(content) if content.strip() else None

    def wait_ready(self, timeout=READY_TIMEOUT):
        """Warten, bis die API antwortet; danach gelten die Vorgaben der App (keine Erkennung, keine Relays)."""
        if self.ready.is_set():
            return True
        deadline = time.time() + timeout
        while time.time() < deadline and self.wanted:
            try:
                self._my_id = self.api("GET", "rest/system/status")["myID"]
                self.api("PATCH", "rest/config/options", OPTIONS)
                self.ready.set()
                return True
            except SyncthingError:
                time.sleep(1)
        return False

    def device_id(self):
        """Geräte-ID dieses Servers (nach ``wait_ready``)."""
        return self._my_id

    def qr_png(self, text):
        """QR-Code als PNG, erzeugt von Syncthing selbst."""
        return self.api("GET", "qr/?text=" + urllib.parse.quote(text), raw=True)

    def pending_devices(self):
        """Geräte, die sich gemeldet haben, aber keinem Client zugeordnet sind."""
        pending = self.api("GET", "rest/cluster/pending/devices") or {}
        return [{"device_id": dev, "name": info.get("name") or "", "address": info.get("address") or "",
                 "time": info.get("time")} for dev, info in sorted(pending.items(), key=lambda x: x[1].get("time") or "")]

    def reconcile(self, clients, title_of):
        """Geräte und Ordner an die Syncthing-Clients angleichen; neue Ordner gekoppelter Geräte annehmen."""
        owners = {c["device_id"]: c for c in clients if c.get("device_id")}
        config = self.api("GET", "rest/config")
        self._apply_devices(config.get("devices") or [], owners, title_of)
        folders = self._drop_foreign_folders(config.get("folders") or [], owners)
        self._accept_offered_folders(folders, owners)

    def _apply_devices(self, devices, owners, title_of):
        current = {d["deviceID"]: d for d in devices if d["deviceID"] != self._my_id}
        for device in current:
            if device not in owners:
                self.api("DELETE", f"rest/config/devices/{device}")
        for device, client in owners.items():
            wanted = wanted_device(client, title_of(client))
            if device not in current or _differs(current[device], wanted):
                self.api("PUT", f"rest/config/devices/{device}", wanted)

    def _drop_foreign_folders(self, folders, owners):
        kept = []
        for folder in folders:
            if _folder_owner(folder, owners, self._my_id):
                kept.append(folder)
            else:
                self.api("DELETE", f"rest/config/folders/{urllib.parse.quote(folder['id'], safe='')}")
        return kept

    def _accept_offered_folders(self, folders, owners):
        known = {f["id"]: f for f in folders}
        offered = self.api("GET", "rest/cluster/pending/folders") or {}
        for folder_id, offer in offered.items():
            for device, info in (offer.get("offeredBy") or {}).items():
                client = owners.get(device)
                if not client:
                    continue
                if folder_id in known:
                    self._warn_taken(folder_id, client, known[folder_id], owners)
                    continue
                known[folder_id] = self._add_folder(folder_id, info.get("label") or "", device, client, known.values())

    def _add_folder(self, folder_id, label, device, client, folders):
        taken = {os.path.basename(f["path"]) for f in folders
                 if os.path.dirname(f["path"]) == inbox(client["name"])}
        path = os.path.join(inbox(client["name"]), folder_dir_name(label, folder_id, taken))
        folder = {**FOLDER_DEFAULTS, "id": folder_id, "label": label or folder_id, "path": path,
                  "devices": [{"deviceID": device}, {"deviceID": self._my_id}]}
        os.makedirs(path, exist_ok=True)
        util.run(["chown", "-R", f"{util.BORG_USER}:{util.BORG_USER}", inbox(client["name"])])
        self.api("PUT", f"rest/config/folders/{urllib.parse.quote(folder_id, safe='')}", folder)
        util.log.info(f"[{client['name']}] Syncthing-Ordner „{folder['label']}“ angenommen: {path}")
        return folder

    def _warn_taken(self, folder_id, client, folder, owners):
        owner = _folder_owner(folder, owners, self._my_id)
        if owner and owner["name"] != client["name"] and (folder_id, client["name"]) not in self._warned_folders:
            self._warned_folders.add((folder_id, client["name"]))
            util.log.warning(f"[{client['name']}] Syncthing-Ordner-ID „{folder_id}“ gehört schon zu "
                             f"„{owner['name']}“; auf dem Gerät eine andere Ordner-ID wählen.")

    def status(self, clients):
        """Zustand je Client: Verbindung des Geräts und Abgleich jedes Ordners."""
        connections = (self.api("GET", "rest/system/connections") or {}).get("connections") or {}
        seen = self.api("GET", "rest/stats/device") or {}
        folders = self.api("GET", "rest/config/folders") or []
        out = {}
        for client in clients:
            device = client.get("device_id")
            conn = connections.get(device) or {} if device else {}
            out[client["name"]] = {
                "paired": bool(device),
                "connected": bool(conn.get("connected")),
                "address": conn.get("address") or "",
                "last_seen": _real_time((seen.get(device) or {}).get("lastSeen")) if device else None,
                "folders": [self._folder_status(f) for f in folders if device and _shared_with(f, device)],
            }
        return out

    def _folder_status(self, folder):
        try:
            db = self.api("GET", "rest/db/status?folder=" + urllib.parse.quote(folder["id"], safe=""))
        except SyncthingError as e:
            db = {"state": "error", "error": str(e)}
        return {"id": folder["id"], "label": folder.get("label") or folder["id"], "path": folder["path"],
                "state": db.get("state") or "", "error": db.get("error") or "",
                "need_bytes": db.get("needBytes") or 0, "global_bytes": db.get("globalBytes") or 0,
                "global_files": db.get("globalFiles") or 0, "sequence": db.get("sequence") or 0}


def _shared_with(folder, device):
    return any(d.get("deviceID") == device for d in folder.get("devices") or [])


def _folder_owner(folder, owners, my_id):
    devices = [d.get("deviceID") for d in folder.get("devices") or [] if d.get("deviceID") != my_id]
    return next((owners[d] for d in devices if d in owners), None)


def _real_time(value):
    return value if value and not value.startswith("1970-") and not value.startswith("0001-") else None
