# SPDX-License-Identifier: GPL-3.0-or-later
"""Oberfläche über HA-Ingress: statische Seite + JSON-API.

Erreichbar nur über den Ingress-Proxy des Supervisors (172.30.32.2); die
Anmeldung übernimmt Home Assistant.
"""

import json
import mimetypes
import os
import re
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import (
    disks,
    downloads,
    haagent,
    identity,
    naming,
    sshd,
    store,
    supervisor,
    transfer,
    util,
)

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
    url = f"ssh://borg@{host}:{port}/borg"
    known = f"[{host}]:{port} {sshd.host_key_pub()}"
    example = naming.format_name(app.template(), c["name"], util.now(), util.now(), 1)
    lines = [
        "# 1. Host-Key des Borg Servers eintragen (einmalig)",
        f"echo '{known}' >> ~/.ssh/known_hosts",
        "",
        "# 2. Verbindung (z. B. in ~/.profile oder im Backup-Skript)",
        "export BORG_RSH='ssh -i ~/.ssh/borg_ha'",
        f"export BORG_REPO='{url}'",
        "",
        "# 3. Backup. Der Server benennt das Archiv selbst, z. B.",
        f"#    {example}",
        "#    (kein borg init nötig; abgebrochene Backups setzt der nächste Lauf fort)",
        "borg create --stats --compression zstd ::backup /pfad/zu/daten",
        "",
        "# Wiederherstellen: nur eigene Archive sind sichtbar",
        "#   borg list    /    borg extract ::<archiv> [pfad]",
        "# Löschen und prune sind gesperrt; die Aufbewahrung regelt die App.",
    ]
    return {"host": host, "port": port, "repo": url, "known_hosts": known, "script": "\n".join(lines),
            "example_name": example}


def archive_list(app):
    """Alle Archive, neueste zuerst, mit Client und (bei HA) dem Backup-Namen."""
    out = []
    for a in reversed(app.repos.items):
        e = {k: a.get(k) for k in ("name", "client", "time", "time_end", "size", "nfiles", "checkpoint", "hostname")}
        info = haagent.decode_comment(a.get("comment")) if a.get("client") == haagent.CLIENT else None
        if info:
            e["ha_name"] = info["meta"].get("name")
        out.append(e)
    return out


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
            m = re.match(r"^/api/downloads/([A-Za-z0-9_-]{10,40})/file$", path)
            if m and method == "GET":
                return self._download(m.group(1))
            if path.startswith("/api/"):
                if method in ("POST", "PUT", "DELETE") and self.headers.get("X-Requested-With") != "borg-ui":
                    raise ApiError(403, "Fehlender Anfrage-Header.")
                result = route(self.app, method, path[4:], self._body() if method != "GET" else {},
                               parse_qs(urlparse(self.path).query))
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

    def _download(self, tok):
        it = downloads.get(tok)
        if not it or it["state"] != "bereit":
            raise ApiError(404, "Download nicht (mehr) vorhanden.")
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", f'attachment; filename="{it["filename"]}"')
        self.send_header("Cache-Control", "no-store")
        if it["fmt"] == "tar.gz":
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            try:
                downloads.stream_targz(it["archive"], self.wfile)
            except (BrokenPipeError, ConnectionError):
                pass
            return None
        self.send_header("Content-Length", str(os.path.getsize(it["path"])))
        self.end_headers()
        with open(it["path"], "rb") as f:
            try:
                shutil.copyfileobj(f, self.wfile, 1024 * 1024)
            except (BrokenPipeError, ConnectionError):
                pass
        return None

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


def route(app, method, path, body, query=None):
    query = query or {}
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
            "ha_backups": {**(app.ha_status or {}), "receiving": haagent.receiving()},
            "identity": identity.status(),
        }

    if parts == ["template-help"] and method == "GET":
        return naming.help_table()

    if parts == ["template-preview"] and method == "GET":
        try:
            return {"example": naming.preview(query.get("t", [""])[0]), "error": None}
        except naming.TemplateError as e:
            return {"example": None, "error": str(e)}

    if parts == ["archives"] and method == "GET":
        app.repos.refresh()
        return {"archives": archive_list(app), "clients": [c["name"] for c in app.store.clients()]
                + [haagent.CLIENT], "space": app.usage_summary(full=True)}

    if parts == ["archives", "delete"] and method == "POST":
        names = body.get("names")
        if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
            raise ApiError(400, "Keine Archive gewählt.")
        have = {a["name"] for a in app.repos.items}
        unknown = [n for n in names if n not in have]
        if unknown:
            raise ApiError(400, f"Nicht (mehr) im Repo: {', '.join(unknown[:5])}")
        if any(j.kind == "delete" and j.state == "läuft" for j in app.jobs.values()):
            raise ApiError(409, "Es wird gerade schon gelöscht.")
        n = len(names)
        job = app.start_job("delete", f"{n} Archiv(e) löschen",
                            lambda: app.delete_archives(names, compact=bool(body.get("compact"))))
        return job.view()

    if parts == ["downloads"] and method == "POST":
        try:
            return downloads.start(str(body.get("archive") or ""), str(body.get("format") or ""),
                                   str(body.get("password") or ""), app.repos.items)
        except downloads.DownloadError as e:
            raise ApiError(400, str(e)) from e

    if len(parts) == 2 and parts[0] == "downloads" and method == "GET":
        v = downloads.view(parts[1])
        if not v:
            raise ApiError(404, "Download nicht (mehr) vorhanden.")
        return v

    if parts == ["ha-agent"] and method == "GET":
        info = supervisor.self_info()
        s = app.store.settings()
        return {"host": info.get("hostname"), "port": haagent.PORT, "token": haagent.token(),
                "lan": bool(s.get("ha_lan")), "lan_from": s.get("ha_lan_from") or "",
                "lan_port": (info.get("network") or {}).get(f"{haagent.PORT}/tcp"),
                "lan_hosts": supervisor.host_addresses()}

    if parts == ["identity"] and method == "POST":
        keep = body.get("keep")
        if keep not in ("disk", "data"):
            raise ApiError(400, "keep: disk oder data.")
        try:
            app.resolve_identity(keep)
        except RuntimeError as e:
            raise ApiError(409, str(e)) from e
        return identity.status()

    if parts == ["refresh"] and method == "POST":
        app.refresh_status(force=True)
        return {"ok": True}

    if parts == ["disks"] and method == "GET":
        return {"disks": disks.overview(app.disk_value), "selected": app.disk_value, "mounted": util.is_mounted()}

    if parts == ["settings"]:
        if method == "GET":
            return {**store.public_settings(app.store.settings()), "detected_hosts": supervisor.host_addresses()}
        if method == "POST":
            old = app.template()
            old_mqtt = store.mqtt_config(app.store.settings())
            s = app.store.set_settings(body)
            if s["archive_template"] != old:
                app.apply_clients()
                app.start_job("rename", "Archive umbenennen", lambda: app.rename_archives(old))
            if store.mqtt_config(s) != old_mqtt:
                app.restart_mqtt()
            transfer.wake()     # geänderte Puffergröße bald anwenden
            return store.public_settings(s)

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
                c = app.store.upsert({**body, "name": parts[1]}, original_name=parts[1])
                app.apply_clients()
                app.refresh_status()
                util.log.info(f"Client '{c['name']}' geändert.")
                return _client_view(app, c)
            if method == "DELETE":
                app.store.delete(parts[1])
                app.apply_clients()
                app.refresh_status()
                util.log.info(f"Zugang für Client '{parts[1]}' entfernt (seine Archive bleiben im Repo).")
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
