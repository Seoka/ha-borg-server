"""Borg als Backup-Speicherort für Home Assistant.

Die Integration custom_components/borg_server meldet in HA einen Backup-
Speicherort an und spricht diese API an. Jedes HA-Backup wird ein Archiv
``ha-<backup_id>`` im lokalen Repo ``repos/homeassistant`` (unverschlüsselt,
HA verwaltet die Aufbewahrung). Die Metadaten von HA (AgentBackup) stehen
als JSON (base64) im Archiv-Kommentar.

Erreichbar nur im internen Netz der Apps (kein Host-Port) und nur mit dem
Token, das die App beim Start erzeugt und per Supervisor-Erkennung an HA
übergibt.
"""

import base64
import hmac
import ipaddress
import json
import os
import re
import secrets
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import supervisor, util

PORT = int(os.environ.get("HA_AGENT_PORT", "8775"))
REPO_NAME = "homeassistant"
REPO = os.path.join(util.REPO_ROOT, REPO_NAME)
TOKEN_FILE = os.path.join(util.DATA_DIR, "ha_agent_token")
COMPRESSION = "auto,zstd,10"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
INTERNAL_NET = ipaddress.ip_network("172.30.32.0/23")
CHUNK = 1024 * 1024
MAX_META = 256 * 1024

_lock = threading.Lock()          # ein Schreibvorgang gleichzeitig
_cache = {"list": None, "stale": None}


class AgentError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def token():
    if not os.path.exists(TOKEN_FILE):
        util.write_json(TOKEN_FILE, {"token": secrets.token_urlsafe(32)})
    return util.read_json(TOKEN_FILE, {})["token"]


def archive(backup_id):
    if not ID_RE.match(backup_id or ""):
        raise AgentError(400, "Ungültige Backup-ID.")
    return f"ha-{backup_id}"


def _borg(args, **kw):
    return util.borg(args, **kw)


def ensure_repo():
    if not util.is_mounted():
        raise AgentError(503, "Backup-Platte nicht eingehängt.")
    if os.path.isfile(os.path.join(REPO, "config")):
        return
    with _lock:
        if os.path.isfile(os.path.join(REPO, "config")):
            return
        os.makedirs(REPO, exist_ok=True)
        import pwd
        p = pwd.getpwnam(util.BORG_USER)
        os.chown(REPO, p.pw_uid, p.pw_gid)
        os.chmod(REPO, 0o700)
        r = _borg(["init", "--encryption=none", REPO], timeout=120)
        if r.returncode != 0:
            raise AgentError(500, f"Repo anlegen fehlgeschlagen: {r.stderr.strip()[-300:]}")
        util.log.info("Repo für Home-Assistant-Backups angelegt.")


def list_backups():
    """Alle HA-Backups mit Metadaten (aus dem Archiv-Kommentar)."""
    ensure_repo()
    if _cache["list"] is not None:
        return _cache["list"]
    if _lock.locked() and _cache["stale"] is not None:
        # Während ein Backup hochgeladen wird, hält borg die Sperre: alten Stand liefern.
        return _cache["stale"]
    r = _borg(["list", "--lock-wait", "600", "--format", "{name}{TAB}{comment}{NUL}", REPO], timeout=900)
    if r.returncode != 0:
        raise AgentError(500, f"borg list: {r.stderr.strip()[-300:]}")
    out = []
    for rec in r.stdout.split("\0"):
        if not rec.strip() or "\t" not in rec:
            continue
        name, comment = rec.split("\t", 1)
        if not name.startswith("ha-") or name.endswith(".checkpoint"):
            continue
        try:
            meta = json.loads(base64.b64decode(comment.strip()))
        except ValueError:
            continue
        out.append(meta)
    _cache["list"] = _cache["stale"] = out
    return out


def get_backup(backup_id):
    archive(backup_id)
    for b in list_backups():
        if b.get("backup_id") == backup_id:
            return b
    raise AgentError(404, "Backup nicht gefunden.")


def delete_backup(backup_id, compact=True):
    name = archive(backup_id)
    get_backup(backup_id)
    with _lock:
        r = _borg(["delete", "--lock-wait", "600", f"{REPO}::{name}"], timeout=3600)
        _cache["list"] = None
        if r.returncode != 0:
            raise AgentError(500, f"borg delete: {r.stderr.strip()[-300:]}")
    util.log.info(f"HA-Backup {backup_id} gelöscht.")
    if compact:
        threading.Thread(target=lambda: _borg(["compact", "--lock-wait", "600", REPO], timeout=6 * 3600),
                         daemon=True).start()


def upload(backup_id, meta, read, length):
    """Tar-Stream aus read() als Archiv sichern. length=None: chunked."""
    name = archive(backup_id)
    ensure_repo()
    # base64: borg ersetzt {Platzhalter} im Kommentar, JSON würde zerlegt
    comment = base64.b64encode(json.dumps(meta, separators=(",", ":")).encode()).decode()
    with _lock:
        _cache["list"] = None
        exists = _borg(["info", "--lock-wait", "600", f"{REPO}::{name}"], timeout=600).returncode == 0
        if exists:
            r = _borg(["delete", "--lock-wait", "600", f"{REPO}::{name}"], timeout=3600)
            if r.returncode != 0:
                raise AgentError(500, f"Altes Archiv nicht ersetzbar: {r.stderr.strip()[-300:]}")
        cmd = ["su-exec", util.BORG_USER, "borg", "create", "--lock-wait", "600", "--compression", COMPRESSION,
               "--comment", comment, "--stdin-name", f"{name}.tar", f"{REPO}::{name}", "-"]
        env = dict(os.environ, **util.borg_env())
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        received = 0
        try:
            for chunk in read():
                proc.stdin.write(chunk)
                received += len(chunk)
            proc.stdin.close()
        except (BrokenPipeError, ConnectionError, OSError) as e:
            proc.kill()
            _, err = proc.communicate()
            _borg(["delete", "--lock-wait", "60", f"{REPO}::{name}.checkpoint"], timeout=600)
            reason = err.decode(errors="replace").strip()[-300:] if isinstance(e, BrokenPipeError) and err else e
            raise AgentError(500, f"Übertragung abgebrochen: {reason}") from e
        _, err = proc.communicate()
        _cache["list"] = None
        if proc.returncode not in (0, 1):
            raise AgentError(500, f"borg create: {err.decode(errors='replace').strip()[-300:]}")
        if length is not None and received != length:
            _borg(["delete", "--lock-wait", "600", f"{REPO}::{name}"], timeout=3600)
            raise AgentError(400, f"Unvollständig: {received} von {length} Bytes.")
    util.log.info(f"HA-Backup {backup_id} gesichert ({received / 2**20:.0f} MiB).")
    return received


def download(backup_id):
    """Prozess, dessen stdout das Tar liefert."""
    name = archive(backup_id)
    get_backup(backup_id)
    cmd = ["su-exec", util.BORG_USER, "borg", "extract", "--lock-wait", "600", "--stdout", f"{REPO}::{name}"]
    env = dict(os.environ, **util.borg_env())
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)


def status():
    """Kurzübersicht für Oberfläche und MQTT."""
    if not util.is_mounted() or not os.path.isfile(os.path.join(REPO, "config")):
        return {"enabled": True, "backups": 0, "last_backup": None, "size": 0}
    try:
        items = list_backups()
    except AgentError as e:
        return {"enabled": True, "error": str(e)}
    last = max((b.get("date") for b in items if b.get("date")), default=None)
    r = util.run(["du", "-sb", REPO], timeout=600)
    size = int(r.stdout.split()[0]) if r.returncode == 0 and r.stdout else None
    return {"enabled": True, "backups": len(items), "last_backup": last, "size": size}


def announce():
    """Zugang per Supervisor-Erkennung an Home Assistant geben."""
    info = supervisor.self_info()
    host = info.get("hostname")
    if not host:
        return
    res = supervisor.api("/discovery", method="POST", body={
        "service": "borg_server",
        "config": {"host": host, "port": PORT, "token": token()},
    })
    if res is not None:
        util.log.info("Home Assistant über den Backup-Speicherort informiert (Erkennung).")


# HTTP ----------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "BorgServerAgent"

    def log_message(self, fmt, *args):
        pass

    def _json(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _auth(self):
        if not util.TEST_MODE:
            try:
                if ipaddress.ip_address(self.client_address[0]) not in INTERNAL_NET:
                    raise AgentError(403, "Nur im internen Netz von Home Assistant.")
            except ValueError as e:
                raise AgentError(403, "Unbekannte Adresse.") from e
        got = self.headers.get("Authorization", "")
        if not hmac.compare_digest(got.encode(), f"Bearer {token()}".encode()):
            raise AgentError(401, "Token fehlt oder ist falsch.")

    def _body_reader(self):
        """Liefert eine Funktion, die den Body in Stücken liest (Content-Length oder chunked)."""
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            def chunked():
                while True:
                    line = self.rfile.readline(1024).strip()
                    size = int(line.split(b";")[0], 16)
                    if size == 0:
                        while self.rfile.readline(1024).strip():
                            pass
                        return
                    left = size
                    while left:
                        part = self.rfile.read(min(CHUNK, left))
                        if not part:
                            raise ConnectionError("Verbindung abgebrochen")
                        left -= len(part)
                        yield part
                    self.rfile.readline(8)
            return chunked, None
        length = int(self.headers.get("Content-Length") or 0)

        def fixed():
            left = length
            while left:
                part = self.rfile.read(min(CHUNK, left))
                if not part:
                    raise ConnectionError("Verbindung abgebrochen")
                left -= len(part)
                yield part
        return fixed, length

    def _route(self, method):
        try:
            self._auth()
            parts = [p for p in self.path.split("?")[0].strip("/").split("/") if p]
            if parts[:2] != ["api", "ha"]:
                raise AgentError(404, "Unbekannt.")
            parts = parts[2:]
            if method == "GET" and parts == ["info"]:
                st = os.statvfs(util.MOUNT_POINT) if util.is_mounted() else None
                return self._json(200, {"ok": util.is_mounted(), "version": os.environ.get("APP_VERSION", "dev"),
                                        "free": st.f_bavail * st.f_frsize if st else None})
            if method == "GET" and parts == ["backups"]:
                return self._json(200, {"backups": list_backups()})
            if len(parts) == 2 and parts[0] == "backups":
                bid = parts[1]
                if method == "GET":
                    return self._json(200, get_backup(bid))
                if method == "DELETE":
                    delete_backup(bid)
                    return self._json(200, {"ok": True})
                if method == "PUT":
                    raw = self.headers.get("X-Backup-Metadata", "")
                    if not raw or len(raw) > MAX_META:
                        raise AgentError(400, "Metadaten fehlen.")
                    try:
                        meta = json.loads(base64.b64decode(raw))
                    except (ValueError, json.JSONDecodeError) as e:
                        raise AgentError(400, "Metadaten ungültig.") from e
                    if meta.get("backup_id") != bid:
                        raise AgentError(400, "Backup-ID passt nicht zu den Metadaten.")
                    read, length = self._body_reader()
                    n = upload(bid, meta, read, length)
                    return self._json(200, {"ok": True, "bytes": n})
            if len(parts) == 3 and parts[0] == "backups" and parts[2] == "download" and method == "GET":
                meta = get_backup(parts[1])
                proc = download(parts[1])
                self.send_response(200)
                self.send_header("Content-Type", "application/x-tar")
                self.send_header("Content-Length", str(meta.get("size")))
                self.end_headers()
                try:
                    while True:
                        part = proc.stdout.read(CHUNK)
                        if not part:
                            break
                        self.wfile.write(part)
                finally:
                    proc.stdout.close()
                    proc.wait()
                    if proc.returncode not in (0, 1):
                        util.log.warning(f"HA-Backup {parts[1]} herunterladen: {proc.stderr.read().decode()[-200:]}")
                        self.close_connection = True
                return None
            raise AgentError(404, "Unbekannt.")
        except AgentError as e:
            self.close_connection = method in ("PUT",)
            return self._json(e.status, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            util.log.warning(f"HA-Agent {method} {self.path}: {e}")
            self.close_connection = True
            return self._json(500, {"error": str(e)})

    def do_GET(self):
        self._route("GET")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")


def serve():
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True, name="ha-agent").start()
    util.log.info(f"Backup-Speicherort für Home Assistant bereit (interner Port {PORT}).")
    return srv
