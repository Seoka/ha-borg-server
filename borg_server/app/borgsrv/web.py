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
    disks,
    downloads,
    fritzmail,
    haagent,
    haapi,
    hakeys,
    hatar,
    identity,
    inflow,
    mqttbrokers,
    naming,
    shelly,
    shellybackup,
    sshd,
    store,
    supervisor,
    syncthing,
    transfer,
    util,
    vault,
)

PORT = int(os.environ.get("INGRESS_PORT", "8099"))
WWW = os.environ.get("WWW_DIR", os.path.join(os.path.dirname(__file__), "..", "www"))
INGRESS_PROXY = "172.30.32.2"
MAX_BODY = 64 * 1024


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _public_client(c):
    v = store.public_view(c)
    if store.is_ha(c):
        v["backup_key"] = hakeys.status(c["name"])
    return v


def _client_view(app, c, token=None):
    v = _public_client(c)
    if store.is_ha(c):
        v["setup"] = ha_setup_info(app, c, token)
    elif store.is_fritzbox(c):
        v["setup"] = fritzbox_setup_info(app, c, token)
    elif store.is_sync(c):
        v["setup"] = sync_setup_info(app, c)
    elif store.is_shelly(c):
        v["setup"] = shelly_setup_info(app, c)
    else:
        v["setup"] = setup_info(app, c)
    return v


def sync_address(app):
    """Adresse, die ein Gerät in Syncthing für diesen Server einträgt (tcp://host:port), oder None ohne Port."""
    port = supervisor.lan_port(syncthing.CONTAINER_PORT)
    if not port:
        return None
    host = app.store.settings().get("client_host") or (supervisor.host_addresses() or ["<ha-adresse>"])[0]
    return f"tcp://{host}:{port}"


def sync_setup_info(app, c):
    """Einrichtung eines Syncthing-Geräts: Geräte-ID und Adresse dieses Servers, Schritte auf dem Gerät."""
    server_id = app.inbox.syncthing.device_id()
    address = sync_address(app)
    lines = [
        "Auf dem Gerät in Syncthing:",
        "1. Gerät hinzufügen: Geräte-ID dieses Servers (QR-Code scannen oder eintragen)",
        f"   {server_id or '<erscheint, sobald Syncthing läuft>'}",
        f"   Adresse: {address or '<erst den Port festlegen>'}",
        "2. Hier in der App das Gerät übernehmen, sobald es sich meldet.",
        "3. Ordner (z. B. Kamera, Dokumente) als „Nur senden“ mit diesem Server teilen.",
        "   Die App nimmt geteilte Ordner selbst an und sichert sie nach dem Abgleich als Archiv.",
    ]
    return {"script": "\n".join(lines), "server_id": server_id, "address": address}


def _lan_host(app):
    return app.store.settings().get("client_host") or (supervisor.host_addresses() or ["<ha-adresse>"])[0]


def fritzbox_setup_info(app, c, password=None):
    """Einrichtung des Push-Service einer Fritzbox: Absender-Daten und (nur direkt nach dem Erzeugen) das Kennwort."""
    port = supervisor.lan_port(fritzmail.CONTAINER_PORT)
    server = f"{_lan_host(app)}:{port}" if port else "<erst den Port festlegen>"
    address = f"{c['name']}@borg-server.lan"
    lines = [
        "In der Fritzbox, die gesichert werden soll:",
        "1. System → Push Service → Absender:",
        f"   E-Mail-Adresse:  {address}",
        f"   Benutzername:    {c['name']}",
        f"   Kennwort:        {password or '<nur direkt nach dem Erzeugen sichtbar; sonst „Neues Kennwort“>'}",
        f"   SMTP-Server:     {server}",
        "   „Dieser Server unterstützt eine sichere Verbindung (SSL)“: aus",
        "   Übernehmen: Die Box schickt eine Testmail, sie erscheint hier in der Übersicht beim Client.",
        "2. System → Push Service → „Einstellungen sichern“ einschalten:",
        f"   Empfänger:       {address}",
        "   Kennwort für die Sicherungsdatei vergeben und im Passwortmanager ablegen",
        "   (ohne dieses Kennwort lässt sich die Sicherung nicht wieder einspielen).",
        "Ab dann schickt die Box ihre Einstellungen vor jedem FRITZ!OS-Update und vor dem Zurücksetzen hierher.",
    ]
    return {"script": "\n".join(lines), "password": password, "server": server, "address": address}


def shelly_setup_info(app, c):
    """Was die App mit einer Shelly macht: nichts auf der Shelly einzurichten."""
    options = store.shelly_options(c)
    lines = [
        f"Auf dem Shelly ist nichts einzurichten. Die App fragt ihn unter http://{store.shelly_endpoint(c)}/rpc ab.",
        f"Jeden Tag ab {options['full_backup_from']}: Einstellungen, Skripte, Zeitpläne, Webhooks und KVS (ohne Neustart).",
        f"Zwischen {options['full_backup_from']} und {options['full_backup_to']}: " + shelly_full_backup_rule(options),
    ]
    return {"script": "\n".join(lines)}


def shelly_full_backup_rule(options):
    """Die Neustart-Bedingungen einer Shelly in einem Satz."""
    if not options["reboot_allowed"]:
        return "kein volles Backup (Neustart ausgeschaltet)."
    conditions = ["sich etwas geändert hat"]
    if options["reboot_only_when_off"]:
        conditions.append("nichts eingeschaltet ist")
    elif options["reboot_max_watts"] is not None:
        conditions.append(f"höchstens {options['reboot_max_watts']} W fließen")
    joined = conditions[0] if len(conditions) == 1 else ", ".join(conditions[:-1]) + " und " + conditions[-1]
    return f"volles Backup mit Neustart, nur wenn {joined}."


def ha_setup_info(app, c, token=None):
    """Einrichtung eines HA-Clients: Adresse, Port und (nur direkt nach dem Erzeugen) das Token."""
    settings = app.store.settings()
    host = settings.get("client_host") or (supervisor.host_addresses() or ["<ha-adresse>"])[0]
    lan_port = supervisor.lan_port(haapi.PORT)
    if c["name"] == store.LOCAL_HA:
        lines = ["Das eigene Home Assistant richtet sich über die Erkennung selbst ein:",
                 "Einstellungen → Geräte & Dienste → „Borg Server“ (entdeckt) → Hinzufügen."]
        return {"script": "\n".join(lines), "token": None}
    lines = ["Im anderen Home Assistant:",
             "1. Ordner custom_components/borg_server aus dem Repo nach /config/custom_components kopieren, HA neu starten.",
             "2. Einstellungen → Geräte & Dienste → Integration hinzufügen → „Borg Server“:",
             f"   Host:  {host}",
             f"   Port:  {lan_port or '<erst unter Clients → Bearbeiten → Verbindung den Port festlegen>'}",
             f"   Token: {token or '<nur direkt nach dem Erzeugen sichtbar; sonst „Neues Token“>'}",
             "3. Einstellungen → System → Backups: Speicherort „Borg Server“ wählen. Verschlüsselung an lassen",
             "   und hier beim Client unter „Backup-Schlüssel“ den Verschlüsselungsschlüssel dieses HA hinterlegen."]
    return {"script": "\n".join(lines), "token": token}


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
    for a in reversed(app.archive_status.items):
        e = {k: a.get(k) for k in ("name", "client", "time", "time_end", "size", "nfiles", "checkpoint", "hostname")}
        info = hatar.decode_comment(a.get("comment")) if haagent.is_ha_client(a.get("client")) else None
        if info:
            e["ha_name"] = info["meta"].get("name")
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
                if isinstance(result, RawResponse):
                    return self._send(200, result.body, result.content_type)
                return self._send(200, result)
            if method != "GET":
                raise ApiError(405, "Nicht erlaubt.")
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


Request = namedtuple("Request", "body query params")
RawResponse = namedtuple("RawResponse", "body content_type")


def _state(app, request):
    return {
        "version": os.environ.get("APP_VERSION", "dev"),
        "server": app.server_state(),
        "repos": app.archive_status.status(),
        "clients": [_public_client(c) for c in app.store.clients()],
        "jobs": [j.view() for j in sorted(app.jobs.all(), key=lambda j: j.started, reverse=True)][:10],
        "host_key": sshd.host_key_fingerprint(),
        "port": supervisor.ssh_port(),
        "lan_port": supervisor.lan_port(haapi.PORT),
        "sync_port": supervisor.lan_port(syncthing.CONTAINER_PORT),
        "mail_port": supervisor.lan_port(fritzmail.CONTAINER_PORT),
        "sync": app.inbox.view(),
        "fritzbox": app.fritzbox.view(),
        "shelly": app.shellys.view(),
        "disk_value": app.disk_value,
        "maintenance_time": app.opts.get("maintenance_time") or "05:00",
        "ha_backups": {**(app.ha_status or {}), "receiving": haagent.receiving()},
        "identity": identity.status(),
        "vault": vault.status(),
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
        raise ApiError(400, "Keine Archive gewählt.")
    existing = {a["name"] for a in app.archive_status.items}
    unknown = [n for n in names if n not in existing]
    if unknown:
        raise ApiError(400, f"Nicht (mehr) im Repo: {', '.join(unknown[:5])}")
    if app.jobs.is_running("delete"):
        raise ApiError(409, "Es wird gerade schon gelöscht.")
    compact = bool(request.body.get("compact"))
    job = app.jobs.start("delete", f"{len(names)} Archiv(e) löschen", lambda: app.delete_archives(names, compact=compact))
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
        raise ApiError(404, "Download nicht (mehr) vorhanden.")
    return view


def _ha_agent(app, request):
    info = supervisor.self_info()
    settings = app.store.settings()
    return {"host": info.get("hostname"), "port": haapi.PORT, "token": haapi.token(),
            "lan_port": supervisor.lan_port(haapi.PORT),
            "lan_hosts": supervisor.host_addresses(), "client_host": settings.get("client_host") or ""}


LAN_CONTAINER_PORTS = (haapi.PORT, syncthing.CONTAINER_PORT, fritzmail.CONTAINER_PORT)


def _set_lan_port(app, request):
    return _set_port(haapi.PORT, request.body.get("port"), "HA-Backups aus dem LAN")


def _set_sync_port(app, request):
    return _set_port(syncthing.CONTAINER_PORT, request.body.get("port"), "Syncthing-Geräte")


def _set_mail_port(app, request):
    return _set_port(fritzmail.CONTAINER_PORT, request.body.get("port"), "Fritzbox-Sicherungen per Mail")


def _set_port(container_port, value, purpose):
    try:
        port = int(value)
    except (TypeError, ValueError) as e:
        raise ApiError(400, "Port: Zahl von 1024 bis 65535.") from e
    if not 1024 <= port <= 65535 or port == supervisor.ssh_port():
        raise ApiError(400, "Port: 1024 bis 65535, nicht der SSH-Port.")
    if any(port == supervisor.lan_port(other) for other in LAN_CONTAINER_PORTS if other != container_port):
        raise ApiError(400, "Diesen Port nutzt die App schon für etwas anderes.")
    if not supervisor.set_lan_port(container_port, port):
        raise ApiError(502, "Der Supervisor hat den Port nicht übernommen.")
    util.log.info(f"Port für {purpose}: {port}. Die App startet neu.")
    threading.Timer(2, supervisor.restart_self).start()
    return {"port": port, "restart": True}


def _resolve_identity(app, request):
    keep = request.body.get("keep")
    if keep not in ("disk", "data"):
        raise ApiError(400, "keep: disk oder data.")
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
        raise ApiError(400, "Zur Bestätigung NEU eintragen.")
    try:
        app.start_vault_over()
    except vault.InvalidKey as e:
        raise ApiError(409, str(e)) from e
    return vault.status()


def _show_master_key(app, request):
    if request.body.get("confirm") is not True:
        raise ApiError(400, "Den Hauptschlüssel gibt es nur nach ausdrücklicher Bestätigung.")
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
        app.jobs.start("rename", "Archive umbenennen", lambda: app.rename_archives(old_template))
    if settings["mqtt_brokers"] != old_brokers:
        app.apply_mqtt()
    transfer.wake()
    return store.public_settings(settings)


def _after_client_change(app):
    app.apply_clients()
    app.inbox.wake.set()
    app.shellys.wake.set()
    app.refresh_status()


def _create_client(app, request):
    if request.body.get("kind") == store.KIND_HA and not supervisor.lan_port(haapi.PORT):
        raise ApiError(400, "Für ein weiteres Home Assistant erst den Port festlegen (Client hinzufügen → Home Assistant).")
    if request.body.get("kind") == store.KIND_SYNC and not supervisor.lan_port(syncthing.CONTAINER_PORT):
        raise ApiError(400, "Für Syncthing-Geräte erst den Port festlegen (Client hinzufügen → Syncthing).")
    if request.body.get("kind") == store.KIND_FRITZBOX and not supervisor.lan_port(fritzmail.CONTAINER_PORT):
        raise ApiError(400, "Für Fritzboxen erst den Port festlegen (Client hinzufügen → Fritzbox).")
    client = app.store.upsert(request.body)
    token = None
    if store.is_ha(client):
        token = app.store.new_ha_token(client["name"])
        client = app.store.get(client["name"])
        util.log.info(f"Home-Assistant-Client '{client['name']}' angelegt.")
    elif store.is_fritzbox(client):
        token = app.store.new_mail_password(client["name"])
        client = app.store.get(client["name"])
        util.log.info(f"Fritzbox-Client '{client['name']}' angelegt.")
    elif store.is_sync(client):
        util.log.info(f"Syncthing-Client '{client['name']}' angelegt.")
    elif store.is_shelly(client):
        util.log.info(f"Shelly-Client '{client['name']}' angelegt ({client['address']}).")
    else:
        util.log.info(f"Client '{client['name']}' angelegt ({store.fingerprint(client['public_key'])}).")
    _after_client_change(app)
    return _client_view(app, client, token)


def _new_client_token(app, request):
    name = request.params[0]
    _existing_client(app, name)
    token = app.store.new_ha_token(name)
    util.log.info(f"Neues Token für Home-Assistant-Client '{name}' erzeugt (das alte gilt nicht mehr).")
    return _client_view(app, app.store.get(name), token)


def _new_mail_password(app, request):
    name = request.params[0]
    if not store.is_fritzbox(_existing_client(app, name)):
        raise ApiError(400, "Nur Fritzbox-Clients haben ein Mail-Kennwort.")
    password = app.store.new_mail_password(name)
    util.log.info(f"Neues Mail-Kennwort für Fritzbox-Client '{name}' erzeugt (das alte gilt nicht mehr).")
    return _client_view(app, app.store.get(name), password)


def _existing_client(app, name):
    client = app.store.get(name)
    if not client:
        raise ApiError(404, "Client nicht gefunden.")
    return client


def _get_client(app, request):
    return _client_view(app, _existing_client(app, request.params[0]))


def _update_client(app, request):
    name = request.params[0]
    before = _existing_client(app, name)
    client = app.store.upsert({**request.body, "name": name}, original_name=name)
    _after_client_change(app)
    util.log.info(f"Client '{client['name']}' geändert.")
    if store.is_ssh(client) and before.get("public_key") != client["public_key"]:
        _log_key_replaced(name, store.fingerprint(before["public_key"]), client)
    return _client_view(app, client)


def _replace_client_key(app, request):
    name = request.params[0]
    _existing_client(app, name)
    client, old_fingerprint = app.store.replace_key(name, request.body.get("public_key", ""))
    _after_client_change(app)
    _log_key_replaced(name, old_fingerprint, client)
    return _client_view(app, client)


def _existing_ha_client(app, name):
    client = _existing_client(app, name)
    if not store.is_ha(client):
        raise ApiError(400, "Nur Home-Assistant-Clients haben einen Backup-Schlüssel.")
    return client


def _set_backup_key(app, request):
    name = request.params[0]
    _existing_ha_client(app, name)
    hakeys.add(name, request.body.get("key", ""))
    util.log.info(f"HA-Backup-Schlüssel für '{name}' hinterlegt; neue Backups werden damit entschlüsselt.")
    return _client_view(app, app.store.get(name))


def _remove_backup_keys(app, request):
    name = request.params[0]
    _existing_ha_client(app, name)
    hakeys.remove(name)
    util.log.info(f"HA-Backup-Schlüssel für '{name}' entfernt.")
    return _client_view(app, app.store.get(name))


def _log_key_replaced(name, old_fingerprint, client):
    util.log.info(f"Schlüssel für Client '{name}' ersetzt ({old_fingerprint} → "
                  f"{store.fingerprint(client['public_key'])}); der alte gilt nicht mehr.")


def _delete_client(app, request):
    name = request.params[0]
    client = _existing_client(app, name)
    app.store.delete(name)
    _after_client_change(app)
    util.log.info(f"Zugang für Client '{name}' entfernt (seine Archive bleiben im Repo).")
    if store.is_sync(client) and util.is_mounted() and syncthing.remove_inbox(name):
        util.log.info(f"[{name}] Syncthing-Eingang gelöscht.")
    if store.is_shelly(client) and util.is_mounted() and shellybackup.remove_work_dir(name):
        util.log.info(f"[{name}] Letzter Stand der Shelly gelöscht.")
    if store.is_fritzbox(client) and util.is_mounted() and fritzmail.remove_work_dir(name):
        util.log.info(f"[{name}] Noch nicht archivierte Fritzbox-Sicherungen gelöscht.")
    return {"ok": True}


def _scan_shellys(app, request):
    text = str(request.body.get("range") or app.store.settings().get("shelly_range") or "").strip()
    whole_network = not text
    if whole_network:
        text = supervisor.home_network() or ""
    if not text:
        raise ApiError(400, "Heimnetz nicht erkannt. Bitte einen Bereich angeben, z. B. 192.168.178.70-89.")
    try:
        addresses = shelly.addresses_in_range(text)
    except ValueError as e:
        raise ApiError(400, str(e)) from e
    known = app.store.shelly_addresses()
    found = shelly.scan(addresses)
    for device in found:
        device["client"] = known.get(device["address"])
    return {"range": text, "whole_network": whole_network, "searched": len(addresses), "found": found}


def _back_up_shelly_now(app, request):
    name = request.params[0]
    if not store.is_shelly(_existing_client(app, name)):
        raise ApiError(400, "Nur Shelly-Clients.")
    app.shellys.request(name)
    return {"ok": True}


def _pair_device(app, request):
    name = request.params[0]
    raw = request.body.get("device_id") or ""
    try:
        device_id = syncthing.normalized_device_id(raw) if raw else ""
    except ValueError as e:
        raise ApiError(400, str(e)) from e
    client = app.store.pair_device(name, device_id)
    _after_client_change(app)
    util.log.info(f"[{name}] Syncthing-Gerät {'zugeordnet: ' + device_id if device_id else 'entfernt'}.")
    return _client_view(app, client)


def _sync_qr(app, request):
    server_id = app.inbox.syncthing.device_id()
    if not server_id:
        raise ApiError(503, "Syncthing läuft noch nicht.")
    try:
        return RawResponse(app.inbox.syncthing.qr_png(server_id), "image/png")
    except syncthing.SyncthingError as e:
        raise ApiError(502, str(e)) from e


def _run(app, request):
    action = request.body.get("action")
    names = [request.body["name"]] if request.body.get("name") else None
    if names and not app.store.get(names[0]):
        raise ApiError(404, "Client nicht gefunden.")
    suffix = f" {names[0]}" if names else ""
    if action == "maintenance":
        job = app.jobs.start("maintenance", "Wartung" + suffix, lambda: app.maintenance(names))
    elif action == "check":
        job = app.jobs.start("maintenance", "Prüfung" + suffix, lambda: app.maintenance(names, only_check=True))
    else:
        raise ApiError(400, "Unbekannte Aktion.")
    return job.view()


def _start_format(app, request):
    return _format(app, request.body)


ANY = "*"
ROUTES = (
    ("GET", ("state",), _state),
    ("GET", ("template-help",), _template_help),
    ("GET", ("template-preview",), _template_preview),
    ("GET", ("archives",), _archives),
    ("POST", ("archives", "delete"), _delete_archives),
    ("POST", ("downloads",), _start_download),
    ("GET", ("downloads", ANY), _download_status),
    ("GET", ("ha-agent",), _ha_agent),
    ("POST", ("identity",), _resolve_identity),
    ("POST", ("refresh",), _refresh),
    ("POST", ("vault", "unlock"), _unlock_vault),
    ("POST", ("vault", "start-over"), _start_vault_over),
    ("POST", ("vault", "master-key"), _show_master_key),
    ("POST", ("ha-port",), _set_lan_port),
    ("POST", ("sync-port",), _set_sync_port),
    ("POST", ("mail-port",), _set_mail_port),
    ("GET", ("sync", "qr"), _sync_qr),
    ("GET", ("disks",), _disks),
    ("GET", ("settings",), _settings),
    ("POST", ("settings",), _save_settings),
    ("POST", ("clients",), _create_client),
    ("GET", ("clients", ANY), _get_client),
    ("POST", ("clients", ANY), _update_client),
    ("DELETE", ("clients", ANY), _delete_client),
    ("POST", ("clients", ANY, "token"), _new_client_token),
    ("POST", ("clients", ANY, "mail-password"), _new_mail_password),
    ("POST", ("clients", ANY, "key"), _replace_client_key),
    ("POST", ("clients", ANY, "backup-key"), _set_backup_key),
    ("DELETE", ("clients", ANY, "backup-key"), _remove_backup_keys),
    ("POST", ("clients", ANY, "device"), _pair_device),
    ("POST", ("clients", ANY, "shelly-now"), _back_up_shelly_now),
    ("POST", ("shelly", "scan"), _scan_shellys),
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


def route(app, method, path, body, query=None):
    """API-Aufruf ausführen (Pfad ohne ``/api``); liefert die Antwort als JSON-fähiges Objekt."""
    parts = [unquote(p) for p in path.strip("/").split("/") if p]
    for route_method, pattern, handler in ROUTES:
        params = _match(pattern, parts) if route_method == method else None
        if params is not None:
            return handler(app, Request(body, query or {}, params))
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
    job = app.jobs.start("format", f"Formatieren {name} ({fs})", lambda: app.format(unchecked, fs, label) or "formatiert")
    return job.view()


def serve(app):
    Handler.app = app
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True, name="web").start()
    util.log.info(f"Oberfläche bereit (Ingress-Port {PORT}).")
    return srv
