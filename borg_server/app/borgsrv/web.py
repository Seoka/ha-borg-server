"""Oberfläche über HA-Ingress: statische Seite + JSON-API.

Erreichbar nur über den Ingress-Proxy des Supervisors (172.30.32.2); die
Anmeldung übernimmt Home Assistant.
"""

import json
import mimetypes
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from . import borgops, disks, haagent, sshd, store, supervisor, util

PORT = int(os.environ.get("INGRESS_PORT", "8099"))
WWW = os.environ.get("WWW_DIR", os.path.join(os.path.dirname(__file__), "..", "www"))
INGRESS_PROXY = "172.30.32.2"
MAX_BODY = 64 * 1024


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _client_view(app, c):
    v = store.public_view(c)
    v["setup"] = setup_info(app, c)
    return v


def setup_info(app, c):
    host = app.store.settings().get("client_host") or (supervisor.host_addresses() or ["<ha-adresse>"])[0]
    port = supervisor.ssh_port()
    repo = f"ssh://borg@{host}:{port}{borgops.repo_path(c['name'])}"
    known = f"[{host}]:{port} {sshd.host_key_pub()}"
    archive = f"{c['name']}-{{now}}"
    lines = [
        "# 1. Host-Key des Borg Servers eintragen (einmalig)",
        f"echo '{known}' >> ~/.ssh/known_hosts",
        "",
        "# 2. Verbindung (z. B. in ~/.profile oder im Backup-Skript)",
        "export BORG_RSH='ssh -i ~/.ssh/borg_ha'",
        f"export BORG_REPO='{repo}'",
        "",
        "# 3. Repo einmalig anlegen",
        "borg init --encryption=none",
        "",
        "# 4. Backup",
        f"borg create --stats --compression zstd ::'{archive}' /pfad/zu/daten",
    ]
    return {"host": host, "port": port, "repo": repo, "known_hosts": known, "script": "\n".join(lines)}


class Handler(BaseHTTPRequestHandler):
    app = None
    server_version = "BorgServer"

    def log_message(self, fmt, *args):  # Zugriffe nicht ins App-Log
        pass

    # Hilfen --------------------------------------------------------------
    def _allowed(self):
        return util.TEST_MODE or self.client_address[0] == INGRESS_PROXY

    def _send(self, status, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ApiError(413, "Anfrage zu groß.")
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except json.JSONDecodeError as e:
            raise ApiError(400, "Ungültiges JSON.") from e

    def _dispatch(self, method):
        if not self._allowed():
            return self._send(403, {"error": "Nur über Home Assistant erreichbar."})
        path = urlparse(self.path).path
        try:
            if path.startswith("/api/"):
                if method in ("POST", "PUT", "DELETE") and self.headers.get("X-Requested-With") != "borg-ui":
                    raise ApiError(403, "Fehlender Anfrage-Header.")
                result = route(self.app, method, path[4:], self._body() if method != "GET" else {})
                return self._send(200, result)
            if method != "GET":
                raise ApiError(405, "Nicht erlaubt.")
            return self._static(path)
        except ApiError as e:
            return self._send(e.status, {"error": str(e)})
        except store.ValidationError as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001 - Fehler in die Oberfläche geben
            util.log.warning(f"API {method} {path}: {e}")
            return self._send(500, {"error": str(e)})

    def _static(self, path):
        name = "index.html" if path in ("", "/") else path.lstrip("/")
        if not re.match(r"^[a-z0-9_.-]+$", name):
            raise ApiError(404, "Nicht gefunden.")
        full = os.path.join(WWW, name)
        if not os.path.isfile(full):
            raise ApiError(404, "Nicht gefunden.")
        with open(full, "rb") as f:
            data = f.read()
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        self._send(200, data, ctype)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")


def route(app, method, path, body):
    parts = [unquote(p) for p in path.strip("/").split("/") if p]

    if parts == ["state"] and method == "GET":
        clients = app.store.clients()
        return {
            "version": os.environ.get("APP_VERSION", "dev"),
            "server": app.server_state(),
            "repos": app.repos.status(),
            "clients": [store.public_view(c) for c in clients],
            "jobs": [j.view() for j in sorted(app.jobs.values(), key=lambda j: j.started, reverse=True)][:10],
            "host_key": sshd.host_key_fingerprint(),
            "port": supervisor.ssh_port(),
            "disk_value": app.disk_value,
            "maintenance_time": app.opts.get("maintenance_time") or "05:00",
            "ha_backups": app.ha_status,
        }

    if parts == ["ha-agent"] and method == "GET":
        return {"host": supervisor.self_info().get("hostname"), "port": haagent.PORT, "token": haagent.token()}

    if parts == ["refresh"] and method == "POST":
        app.refresh_status(force=True)
        return {"ok": True}

    if parts == ["disks"] and method == "GET":
        return {"disks": disks.overview(app.disk_value), "selected": app.disk_value, "mounted": util.is_mounted()}

    if parts == ["settings"]:
        if method == "GET":
            return {**app.store.settings(), "detected_hosts": supervisor.host_addresses()}
        if method == "POST":
            return app.store.set_settings(body)

    if parts and parts[0] == "clients":
        if len(parts) == 1 and method == "POST":
            c = app.store.upsert(body)
            app.apply_clients()
            app.refresh_status()
            util.log.info(f"Client '{c['name']}' angelegt ({store.fingerprint(c['public_key'])}).")
            return _client_view(app, c)
        if len(parts) == 2:
            c = app.store.get(parts[1])
            if not c:
                raise ApiError(404, "Client nicht gefunden.")
            if method == "GET":
                return _client_view(app, c)
            if method == "POST":
                body = dict(body)
                if body.get("passphrase") == "":
                    body["passphrase"] = None if not body.get("clear_passphrase") else ""
                c = app.store.upsert({**body, "name": parts[1]}, original_name=parts[1])
                app.apply_clients()
                app.refresh_status()
                util.log.info(f"Client '{c['name']}' geändert.")
                return _client_view(app, c)
            if method == "DELETE":
                app.store.delete(parts[1])
                app.apply_clients()
                app.refresh_status()
                util.log.info(f"Zugang für Client '{parts[1]}' entfernt (Repo-Daten bleiben auf der Platte).")
                return {"ok": True}

    if parts == ["run"] and method == "POST":
        action = body.get("action")
        names = [body["name"]] if body.get("name") else None
        if names and not app.store.get(names[0]):
            raise ApiError(404, "Client nicht gefunden.")
        if action == "maintenance":
            job = app.start_job("maintenance", "Wartung" + (f" {names[0]}" if names else ""),
                                lambda: app.maintenance(names))
        elif action == "check":
            job = app.start_job("maintenance", "Prüfung" + (f" {names[0]}" if names else ""),
                                lambda: app.maintenance(names, only_check=True))
        else:
            raise ApiError(400, "Unbekannte Aktion.")
        return job.view()

    if parts == ["format"] and method == "POST":
        return _format(app, body)

    raise ApiError(404, "Unbekannter Aufruf.")


def _format(app, body):
    dev = disks.resolve(app.disk_value)
    if not dev:
        raise ApiError(400, "Keine Platte ausgewählt oder nicht gefunden.")
    name = os.path.basename(dev)
    if (body.get("confirm") or "").strip() != name:
        raise ApiError(400, f"Zur Bestätigung genau „{name}“ eintippen.")
    fs = body.get("filesystem", "ext4")
    if fs not in ("ext4", "xfs", "btrfs"):
        raise ApiError(400, "Dateisystem: ext4, xfs oder btrfs.")
    label = body.get("label") or "borgbackup"
    if not re.match(r"^[A-Za-z0-9_-]{1,12}$", label):
        raise ApiError(400, "Label: bis 12 Zeichen, a–z, 0–9, - und _.")
    unchecked = bool(body.get("unchecked"))
    job = app.start_job("format", f"Formatieren {name} ({fs})", lambda: app.format(unchecked, fs, label) or "formatiert")
    return job.view()


def serve(app):
    Handler.app = app
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True, name="web").start()
    util.log.info(f"Oberfläche bereit (Ingress-Port {PORT}).")
    return srv
