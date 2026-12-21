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
from collections import namedtuple
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import (
    core,
    disks,
    downloads,
    i18n,
    identity,
    inflow,
    mqttbrokers,
    naming,
    sshd,
    store,
    supervisor,
    transfer,
    util,
    vault,
)
from .i18n import tr

PORT = int(os.environ.get("INGRESS_PORT", "8099"))
WWW = os.environ.get("WWW_DIR", os.path.join(os.path.dirname(__file__), "..", "www"))
INGRESS_PROXY = "172.30.32.2"
MAX_BODY = 64 * 1024


ApiError = core.ApiError
RawResponse = core.RawResponse


def client_view(app, c, secret=None):
    """Client für die Oberfläche samt Einrichtungshilfe; ``secret`` (Token, Kennwort) nur direkt nach dem Erzeugen."""
    return {**store.public_view(c), "setup": app.sources.for_client(c).setup_info(c, secret)}


def archive_list(app):
    """Alle Archive, neueste zuerst, mit Client und den Angaben der Herkunftsart (z. B. Name des HA-Backups)."""
    out = []
    for a in reversed(app.archive_status.items):
        e = {k: a.get(k) for k in ("name", "client", "time", "time_end", "size", "nfiles", "checkpoint", "hostname")}
        e.update(app.sources.describe_archive(a))
        out.append(e)
    return out


class Handler(BaseHTTPRequestHandler):
    app = None
    server_version = "BorgServer"

    def log_message(self, fmt, *args):
        """Zugriffe nicht ins App-Log schreiben."""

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
            raise ApiError(413, tr("Anfrage zu groß."))
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except json.JSONDecodeError as e:
            raise ApiError(400, tr("Ungültiges JSON.")) from e

    def _dispatch(self, method):
        with i18n.use(i18n.choose(self.headers.get("Accept-Language"))):
            return self._dispatch_in_language(method)

    def _dispatch_in_language(self, method):
        if not self._allowed():
            return self._send(403, {"error": tr("Nur über Home Assistant erreichbar.")})
        path = urlparse(self.path).path
        try:
            m = re.match(r"^/api/downloads/([A-Za-z0-9_-]{10,40})/file$", path)
            if m and method == "GET":
                return self._download(m.group(1))
            if path.startswith("/api/"):
                if method in ("POST", "PUT", "DELETE") and self.headers.get("X-Requested-With") != "borg-ui":
                    raise ApiError(403, tr("Fehlender Anfrage-Header."))
                result = route(self.app, method, path[4:], self._body() if method != "GET" else {},
                               parse_qs(urlparse(self.path).query))
                if isinstance(result, RawResponse):
                    return self._send(200, result.body, result.content_type)
                return self._send(200, result)
            if method != "GET":
                raise ApiError(405, tr("Nicht erlaubt."))
            return self._static(path)
        except ApiError as e:
            return self._send(e.status, {"error": str(e)})
        except store.ValidationError as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:
            util.log.warning(f"API {method} {path}: {e}")
            return self._send(500, {"error": str(e)})

    def _download(self, tok):
        it = downloads.get(tok)
        if not it or it["state"] != "bereit":
            raise ApiError(404, tr("Download nicht (mehr) vorhanden."))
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
            raise ApiError(404, tr("Nicht gefunden."))
        full = os.path.join(WWW, name)
        if not os.path.isfile(full):
            raise ApiError(404, tr("Nicht gefunden."))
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


Request = namedtuple("Request", "body query params")


def _state(app, request):
    return {
        "version": os.environ.get("APP_VERSION", "dev"),
        "server": app.server_state(),
        "repos": app.archive_status.status(),
        "clients": [store.public_view(c) for c in app.store.clients()],
        "jobs": [j.view() for j in sorted(app.jobs.all(), key=lambda j: j.started, reverse=True)][:10],
        "host_key": sshd.host_key_fingerprint(),
        "port": supervisor.ssh_port(),
        **{s.port_state_key: supervisor.lan_port(s.container_port) for s in app.sources.with_port()},
        **app.sources.views(),
        "kinds": [s.describe() for s in app.sources],
        "disk_value": app.disk_value,
        "maintenance_time": app.opts.get("maintenance_time") or "05:00",
        "identity": identity.status(),
        "vault": vault.status(),
        "overview_layout": app.store.overview_layout(),
    }


def _template_help(app, request):
    return naming.help_table()


def _template_preview(app, request):
    try:
        return {"example": naming.preview(request.query.get("t", [""])[0]), "error": None}
    except naming.TemplateError as e:
        return {"example": None, "error": str(e)}


def _archives(app, request):
    app.archive_status.refresh()
    return {"archives": archive_list(app), "clients": [c["name"] for c in app.store.clients()],
            "space": app.usage_summary(full=True)}


def _delete_archives(app, request):
    names = request.body.get("names")
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        raise ApiError(400, tr("Keine Archive gewählt."))
    existing = {a["name"] for a in app.archive_status.items}
    unknown = [n for n in names if n not in existing]
    if unknown:
        raise ApiError(400, f"Nicht (mehr) im Repo: {', '.join(unknown[:5])}")
    if app.jobs.is_running("delete"):
        raise ApiError(409, tr("Es wird gerade schon gelöscht."))
    compact = bool(request.body.get("compact"))
    job = app.jobs.start("delete", tr("{count} Archiv(e) löschen", count=len(names)), lambda: app.delete_archives(names, compact=compact))
    return job.view()


def _start_download(app, request):
    body = request.body
    try:
        return downloads.start(str(body.get("archive") or ""), str(body.get("format") or ""),
                               str(body.get("password") or ""), app.archive_status.items)
    except downloads.DownloadError as e:
        raise ApiError(400, str(e)) from e


def _download_status(app, request):
    view = downloads.view(request.params[0])
    if not view:
        raise ApiError(404, tr("Download nicht (mehr) vorhanden."))
    return view


def _port_route(source):
    return lambda app, request: _set_port(app, source.container_port, request.body.get("port"), source.port_purpose)


def _set_port(app, container_port, value, purpose):
    try:
        port = int(value)
    except (TypeError, ValueError) as e:
        raise ApiError(400, tr("Port: Zahl von 1024 bis 65535.")) from e
    if not 1024 <= port <= 65535 or port == supervisor.ssh_port():
        raise ApiError(400, tr("Port: 1024 bis 65535, nicht der SSH-Port."))
    if any(port == supervisor.lan_port(other.container_port) for other in app.sources.with_port()
           if other.container_port != container_port):
        raise ApiError(400, tr("Diesen Port nutzt die App schon für etwas anderes."))
    if not supervisor.set_lan_port(container_port, port):
        raise ApiError(502, tr("Der Supervisor hat den Port nicht übernommen."))
    util.log.info(f"Port für {purpose}: {port}. Die App startet neu.")
    threading.Timer(2, supervisor.restart_self).start()
    return {"port": port, "restart": True}


def _resolve_identity(app, request):
    keep = request.body.get("keep")
    if keep not in ("disk", "data"):
        raise ApiError(400, tr("keep: disk oder data."))
    try:
        app.resolve_identity(keep)
    except RuntimeError as e:
        raise ApiError(409, str(e)) from e
    return identity.status()


def _unlock_vault(app, request):
    try:
        app.unlock_vault(str(request.body.get("key") or ""))
    except vault.InvalidKey as e:
        raise ApiError(400, str(e)) from e
    return vault.status()


def _start_vault_over(app, request):
    if request.body.get("confirm") != "NEU":
        raise ApiError(400, tr("Zur Bestätigung NEU eintragen."))
    try:
        app.start_vault_over()
    except vault.InvalidKey as e:
        raise ApiError(409, str(e)) from e
    return vault.status()


def _show_master_key(app, request):
    if request.body.get("confirm") is not True:
        raise ApiError(400, tr("Den Hauptschlüssel gibt es nur nach ausdrücklicher Bestätigung."))
    try:
        shown = vault.master_key()
    except vault.Locked as e:
        raise ApiError(409, str(e)) from e
    util.log.info("Hauptschlüssel des Tresors in der Oberfläche angezeigt.")
    return shown


def _refresh(app, request):
    app.refresh_status(force=True)
    return {"ok": True}


def _disks(app, request):
    return {"disks": disks.overview(app.disk_value), "selected": app.disk_value, "mounted": util.is_mounted()}


def _settings(app, request):
    return {**store.public_settings(app.store.settings()), "detected_hosts": supervisor.host_addresses(),
            "mqtt_connected": app.mqtt.status(), "mqtt_data_groups": mqttbrokers.DATA_GROUPS,
            "client_names": [c["name"] for c in app.store.clients()], "buffer_recommendation": inflow.recommendation()}


def _save_settings(app, request):
    old_template = app.template()
    old_brokers = app.store.settings()["mqtt_brokers"]
    settings = app.store.set_settings(request.body)
    if settings["archive_template"] != old_template:
        app.apply_clients()
        app.jobs.start("rename", tr("Archive umbenennen"), lambda: app.rename_archives(old_template))
    if settings["mqtt_brokers"] != old_brokers:
        app.apply_mqtt()
    transfer.wake()
    return store.public_settings(settings)


def _save_overview_layout(app, request):
    return app.store.set_overview_layout(request.body)


def _create_client(app, request):
    source = app.sources.get(request.body.get("kind") or "ssh")
    problem = source.can_create() if source else None
    if problem:
        raise ApiError(400, problem)
    client = app.store.upsert(request.body)
    source = app.sources.for_client(client)
    secret = source.on_created(client)
    client = app.store.get(client["name"])
    util.log.info(source.created_message(client))
    app.clients_changed()
    return client_view(app, client, secret)


def _existing_client(app, name):
    client = app.store.get(name)
    if not client:
        raise ApiError(404, tr("Client nicht gefunden."))
    return client


def _get_client(app, request):
    return client_view(app, _existing_client(app, request.params[0]))


def _update_client(app, request):
    name = request.params[0]
    before = _existing_client(app, name)
    client = app.store.upsert({**request.body, "name": name}, original_name=name)
    app.clients_changed()
    util.log.info(f"Client '{client['name']}' geändert.")
    app.sources.for_client(client).on_updated(before, client)
    return client_view(app, client)


def _delete_client(app, request):
    name = request.params[0]
    client = _existing_client(app, name)
    app.store.delete(name)
    app.clients_changed()
    util.log.info(f"Zugang für Client '{name}' entfernt (seine Archive bleiben im Repo).")
    message = app.sources.for_client(client).on_deleted(client)
    if message:
        util.log.info(message)
    return {"ok": True}


def _run(app, request):
    action = request.body.get("action")
    names = [request.body["name"]] if request.body.get("name") else None
    if names and not app.store.get(names[0]):
        raise ApiError(404, tr("Client nicht gefunden."))
    suffix = f" {names[0]}" if names else ""
    if action == "maintenance":
        job = app.jobs.start("maintenance", "Wartung" + suffix, lambda: app.maintenance(names))
    elif action == "check":
        job = app.jobs.start("maintenance", tr("Prüfung") + suffix, lambda: app.maintenance(names, only_check=True))
    else:
        raise ApiError(400, tr("Unbekannte Aktion."))
    return job.view()


def _start_format(app, request):
    return _format(app, request.body)


ANY = "*"
def _language(app, request):
    language = i18n.current()
    return {"language": language, "languages": i18n.languages(), "messages": i18n.catalog(language)}


ROUTES = (
    ("GET", ("language",), _language),
    ("GET", ("state",), _state),
    ("GET", ("template-help",), _template_help),
    ("GET", ("template-preview",), _template_preview),
    ("GET", ("archives",), _archives),
    ("POST", ("archives", "delete"), _delete_archives),
    ("POST", ("downloads",), _start_download),
    ("GET", ("downloads", ANY), _download_status),
    ("POST", ("identity",), _resolve_identity),
    ("POST", ("refresh",), _refresh),
    ("POST", ("vault", "unlock"), _unlock_vault),
    ("POST", ("vault", "start-over"), _start_vault_over),
    ("POST", ("vault", "master-key"), _show_master_key),
    ("GET", ("disks",), _disks),
    ("GET", ("settings",), _settings),
    ("POST", ("settings",), _save_settings),
    ("POST", ("overview-layout",), _save_overview_layout),
    ("POST", ("clients",), _create_client),
    ("GET", ("clients", ANY), _get_client),
    ("POST", ("clients", ANY), _update_client),
    ("DELETE", ("clients", ANY), _delete_client),
    ("POST", ("run",), _run),
    ("POST", ("format",), _start_format),
)


def _match(pattern, parts):
    if len(pattern) != len(parts):
        return None
    params = []
    for expected, actual in zip(pattern, parts, strict=True):
        if expected == ANY:
            params.append(actual)
        elif expected != actual:
            return None
    return params


def _source_routes(app):
    ports = [("POST", (s.port_route,), _port_route(s)) for s in app.sources.with_port()]
    own = [(r.method, r.pattern, lambda app, request, handler=r.handler: handler(request))
           for r in app.sources.routes()]
    return ports + own


def route(app, method, path, body, query=None):
    """API-Aufruf ausführen (Pfad ohne ``/api``); liefert die Antwort als JSON-fähiges Objekt.

    Erst die Aufrufe des Kerns, dann die der Herkunftsarten (``Source.routes``).
    """
    parts = [unquote(p) for p in path.strip("/").split("/") if p]
    for route_method, pattern, handler in (*ROUTES, *_source_routes(app)):
        params = _match(pattern, parts) if route_method == method else None
        if params is not None:
            return handler(app, Request(body, query or {}, params))
    raise ApiError(404, tr("Unbekannter Aufruf."))


def _format(app, body):
    dev = disks.resolve(app.disk_value)
    if not dev:
        raise ApiError(400, tr("Keine Platte ausgewählt oder nicht gefunden."))
    name = os.path.basename(dev)
    if (body.get("confirm") or "").strip() != name:
        raise ApiError(400, tr("Zur Bestätigung genau „{name}“ eintippen.", name=name))
    fs = body.get("filesystem", "ext4")
    if fs not in ("ext4", "xfs", "btrfs"):
        raise ApiError(400, tr("Dateisystem: ext4, xfs oder btrfs."))
    label = body.get("label") or "borgbackup"
    if not re.match(r"^[A-Za-z0-9_-]{1,12}$", label):
        raise ApiError(400, tr("Label: bis 12 Zeichen, a–z, 0–9, - und _."))
    unchecked = bool(body.get("unchecked"))
    job = app.jobs.start("format", f"Formatieren {name} ({fs})", lambda: app.format(unchecked, fs, label) or "formatiert")
    return job.view()


def serve(app):
    Handler.app = app
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True, name="web").start()
    util.log.info(f"Oberfläche bereit (Ingress-Port {PORT}).")
    return srv
