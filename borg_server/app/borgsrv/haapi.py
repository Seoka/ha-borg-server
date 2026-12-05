# SPDX-License-Identifier: GPL-3.0-or-later
"""HTTP-API des HA-Backup-Speicherorts (Port 8775) für die Integration ``custom_components/borg_server``.

Erreichbar im internen Netz von Home Assistant; aus dem LAN nur, solange es HA-Clients auf anderen Geräten gibt.
Das Token bestimmt den HA-Client: das Token der Supervisor-Erkennung gehört zu
``homeassistant``, jeder weitere HA-Client hat ein eigenes Token.
"""

import base64
import hmac
import ipaddress
import json
import os
import secrets
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import haagent, identity, repo, supervisor, util

PORT = int(os.environ.get("HA_AGENT_PORT", "8775"))
TOKEN_FILE = os.path.join(util.DATA_DIR, "ha_agent_token")
INTERNAL_NET = ipaddress.ip_network("172.30.32.0/23")
CHUNK = 1024 * 1024
MAX_META = 256 * 1024

_lan = {"allowed": lambda: False}
_clients = {"for_token": lambda token: None, "remember": lambda name, address: False}


def configure(lan_fn, client_for_token=None, remember_address=None):
    """Rückrufe: LAN offen?, HA-Client zu einem Token (oder None), erkannte Adresse eines Clients festhalten."""
    _lan["allowed"] = lan_fn
    _clients["for_token"] = client_for_token or (lambda token: None)
    _clients["remember"] = remember_address or (lambda name, address: False)


def address_allowed(addr):
    """Internes Netz von Home Assistant immer; aus dem LAN nur, solange es HA-Clients auf anderen Geräten gibt."""
    if ipaddress.ip_address(addr) in INTERNAL_NET:
        return True
    return bool(_lan["allowed"]())


def _in_networks(addr, allowed_from):
    ip = ipaddress.ip_address(addr)
    return any(ip in ipaddress.ip_network(n.strip(), strict=False) for n in allowed_from.split(",") if n.strip())


def token():
    """Zugangstoken des Speicherorts (beim ersten Aufruf erzeugt und auf die Platte gespiegelt)."""
    if not os.path.exists(TOKEN_FILE):
        util.write_json(TOKEN_FILE, {"token": secrets.token_urlsafe(32)})
        try:
            identity.save()
        except OSError as e:
            util.log.warning(f"Token nicht auf die Platte gespiegelt: {e}")
    return util.read_json(TOKEN_FILE, {})["token"]


def announce():
    """Zugang per Supervisor-Erkennung an Home Assistant geben."""
    host = supervisor.self_info().get("hostname")
    if not host:
        return
    res = supervisor.api("/discovery", method="POST", body={
        "service": "borg_server",
        "config": {"host": host, "port": PORT, "token": token()},
    })
    if res is not None:
        util.log.info("Home Assistant über den Backup-Speicherort informiert (Erkennung).")



class Handler(BaseHTTPRequestHandler):
    """HTTP-Anfragen der Integration."""

    protocol_version = "HTTP/1.1"
    server_version = "BorgServerAgent"

    def log_message(self, fmt, *args):
        """Zugriffe nicht ins App-Log schreiben."""

    def _json(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _auth(self):
        if not util.TEST_MODE:
            self._check_address(address_allowed, "Nur im internen Netz von Home Assistant oder für eingerichtete HA-Clients.")
        got = self.headers.get("Authorization", "")
        if hmac.compare_digest(got.encode(), f"Bearer {token()}".encode()):
            return haagent.CLIENT
        client = _clients["for_token"](got.removeprefix("Bearer ")) if got.startswith("Bearer ") else None
        if not client:
            raise haagent.AgentError(401, "Token fehlt oder ist falsch.")
        if not util.TEST_MODE:
            self._check_client_address(client)
        return client["name"]

    def _check_client_address(self, client):
        if client.get("allowed_mode") == "detected" and not client.get("allowed_from"):
            if _clients["remember"](client["name"], self.client_address[0]):
                util.log.info(f"[{client['name']}] Adresse erkannt und festgehalten: {self.client_address[0]}")
            return
        if client.get("allowed_from"):
            self._check_address(lambda addr: _in_networks(addr, client["allowed_from"]),
                                f"Client „{client['name']}“ ist nur von seinen erlaubten Adressen erreichbar.")

    def _check_address(self, allowed, message):
        try:
            if not allowed(self.client_address[0]):
                raise haagent.AgentError(403, message)
        except ValueError as e:
            raise haagent.AgentError(403, "Unbekannte Adresse.") from e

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

    def _send_stream(self, f, size):
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-tar")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            shutil.copyfileobj(f, self.wfile, CHUNK)
        finally:
            f.close()

    def _send_file(self, path, delete_after=False):
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-tar")
            self.send_header("Content-Length", str(os.path.getsize(path)))
            self.end_headers()
            with open(path, "rb") as f:
                shutil.copyfileobj(f, self.wfile, CHUNK)
        finally:
            if delete_after and os.path.exists(path):
                os.unlink(path)

    def _route(self, method):
        try:
            client = self._auth()
            parts = [p for p in self.path.split("?")[0].strip("/").split("/") if p]
            if parts[:2] != ["api", "ha"]:
                raise haagent.AgentError(404, "Unbekannt.")
            return self._dispatch(method, parts[2:], client)
        except haagent.AgentError as e:
            self.close_connection = method in ("PUT",)
            return self._json(e.status, {"error": str(e)})
        except Exception as e:
            util.log.warning(f"HA-Agent {method} {self.path}: {e}")
            self.close_connection = True
            return self._json(500, {"error": str(e)})

    def _dispatch(self, method, parts, client):
        if method == "GET" and parts == ["info"]:
            return self._info(client)
        if method == "GET" and parts == ["backups"]:
            return self._json(200, {"backups": haagent.list_backups(client)})
        if len(parts) == 2 and parts[0] == "backups":
            return self._backup(method, haagent.check_id(parts[1]), client)
        if len(parts) == 3 and parts[0] == "backups" and parts[2] == "download" and method == "GET":
            return self._download(haagent.check_id(parts[1]), client)
        raise haagent.AgentError(404, "Unbekannt.")

    def _info(self, client):
        ok = repo.available()
        return self._json(200, {"ok": ok, "version": os.environ.get("APP_VERSION", "dev"), "client": client,
                                "free": util.free_bytes() if ok else None})

    def _backup(self, method, backup_id, client):
        if method == "GET":
            return self._json(200, haagent.get_backup(backup_id, client))
        if method == "DELETE":
            haagent.delete_backup(backup_id, client)
            return self._json(200, {"ok": True})
        if method == "PUT":
            read, length = self._body_reader()
            received = haagent.upload(backup_id, self._upload_metadata(backup_id), read, length, client)
            return self._json(200, {"ok": True, "bytes": received})
        raise haagent.AgentError(404, "Unbekannt.")

    def _upload_metadata(self, backup_id):
        raw = self.headers.get("X-Backup-Metadata", "")
        if not raw or len(raw) > MAX_META:
            raise haagent.AgentError(400, "Metadaten fehlen.")
        try:
            meta = json.loads(base64.b64decode(raw))
        except (ValueError, json.JSONDecodeError) as e:
            raise haagent.AgentError(400, "Metadaten ungültig.") from e
        if meta.get("backup_id") != backup_id:
            raise haagent.AgentError(400, "Backup-ID passt nicht zu den Metadaten.")
        return meta

    def _download(self, backup_id, client):
        haagent.get_backup(backup_id, client)
        queued = haagent.open_queued(backup_id, client)
        if queued:
            return self._send_stream(*queued)
        dest = os.path.join(repo.workdir("tmp"), f"ha-{client}-{backup_id}-{secrets.token_hex(4)}.tar")
        haagent.rebuild(backup_id, dest, client)
        return self._send_file(dest, delete_after=True)

    def do_GET(self):
        """GET /api/ha/info, /backups, /backups/<id>, /backups/<id>/download."""
        self._route("GET")

    def do_PUT(self):
        """PUT /api/ha/backups/<id>: Backup hochladen (Metadaten im Kopf X-Backup-Metadata)."""
        self._route("PUT")

    def do_DELETE(self):
        """DELETE /api/ha/backups/<id>."""
        self._route("DELETE")


def serve():
    """HTTP-Server und Übernahme-Thread starten."""
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True, name="ha-agent").start()
    haagent.start_worker()
    util.log.info(f"Backup-Speicherort für Home Assistant bereit (interner Port {PORT}).")
    return srv
