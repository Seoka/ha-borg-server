# SPDX-License-Identifier: GPL-3.0-or-later
"""Herkunftsart Home Assistant: Backups kommen über den Backup-Speicherort „Borg Server“.

Den Client ``homeassistant`` (das HA, in dem die App läuft) gibt es immer; sein Token kommt über die
Supervisor-Erkennung. Jeder weitere HA-Client hat ein eigenes Token, von dem nur der Hash gespeichert wird.
Module: ``haagent`` (Annehmen, Puffern, Übernehmen ins Repo), ``haapi`` (HTTP-API), ``hatar``/``hacrypt``
(HA-Backup-Format und Verschlüsselung), ``hakeys`` (Backup-Schlüssel im Tresor).
"""

import hmac
import secrets

from ... import store, supervisor, util
from ...i18n import tr, tr_later
from ..base import Download, Route, Source
from . import haagent, haapi, hacrypt, hakeys, hatar

LOCAL_HA = haagent.CLIENT
LOCAL_HA_TITLE = tr_later("Dieses Home Assistant")
LEGACY_LAN_SETTINGS = ("ha_lan", "ha_lan_from")


def is_local(client):
    """Ist das der Client des Home Assistant, in dem die App läuft?"""
    return client.get("name") == LOCAL_HA


def _check_ha_download(archive, fmt):
    info = hatar.decode_comment(archive.get("comment"))
    if not haagent.is_ha_client(archive.get("client")) or not info:
        raise store.ValidationError(tr("Als HA-Backup lassen sich nur Archive von Home Assistant herunterladen."))
    if fmt == "ha-newkey" and hatar.stored_encrypted(info["layout"]):
        raise store.ValidationError(tr("Teile dieses Backups liegen noch verschlüsselt im Archiv (beim Ankommen "
                                    "fehlte der Schlüssel); mit neuem Schlüssel geht es deshalb nicht."))
    if fmt == "ha-newkey" and not hatar.key_fingerprints(info["layout"]):
        raise store.ValidationError(tr("Dieses Backup kam unverschlüsselt an; einen neuen Schlüssel gibt es nur für "
                                    "verschlüsselt angekommene und entschlüsselt abgelegte Backups."))


def _build_ha_download(archive, out, new_key):
    haagent.rebuild_archive(archive["name"], hatar.decode_comment(archive.get("comment")), out,
                            archive.get("client"), new_key)
    return new_key


class HomeAssistantSource(Source):
    """Home-Assistant-Instanzen, die ihre Backups über den Speicherort „Borg Server“ schicken."""

    kind = "ha"
    label = tr_later("Home-Assistant")
    display_label = tr_later("Home Assistant")
    option_label = tr_later("Home Assistant (weitere Instanz als Backup-Speicherort)")
    badge = tr_later("Home Assistant")
    add_text = (tr_later("Ein weiteres Home Assistant legt seine Backups über die Integration „Borg Server“ hier ab, mit "
                "eigenem Token. Die Aufbewahrung regelt die App."))
    own_retention = True
    port_example = 8775
    port_question = tr_later("für Backups anderer Home Assistants")
    port_after = tr_later("In bereits eingerichteten Home Assistants den Port in der Integration anpassen.")
    port_note = tr_later("Dafür braucht die App einen Port im LAN, über den das andere Home Assistant sie erreicht.")
    port_lost = (tr_later("Kein Port im LAN festgelegt: dieses Home Assistant erreicht die App nicht. Unter „Bearbeiten“ → "
                 "Verbindung festlegen."))
    no_key_message = tr_later("Ein Home-Assistant-Client hat keinen Schlüssel, sondern ein Token („Neues Token“).")
    container_port = haapi.PORT
    port_route = "ha-port"
    port_state_key = "lan_port"
    port_purpose = "HA-Backups aus dem LAN"
    port_missing = tr_later("Für ein weiteres Home Assistant erst den Port festlegen (Client hinzufügen → Home Assistant).")
    hidden_fields = ("token_hash",)
    status_key = "ha_backups"
    detects_address = True
    downloads = {
        "ha": Download("", "tar", 1, lambda a: _check_ha_download(a, "ha"),
                       lambda a, tmp, out, extract: _build_ha_download(a, out, None),
                       tr_later("HA-Backup (.tar, zum Wiederherstellen)")),
        "ha-newkey": Download("-neuer-schluessel", "tar", 1, lambda a: _check_ha_download(a, "ha-newkey"),
                              lambda a, tmp, out, extract: _build_ha_download(a, out, hacrypt.new_key()),
                              tr_later("HA-Backup mit neuem Schlüssel (.tar, zum Wiederherstellen)"),
                              tr_later("Neuer Schlüssel des Backups. Beim Wiederherstellen in Home Assistant eingeben. "
                              "Er wird nur jetzt angezeigt:")),
    }

    def __init__(self, core):
        super().__init__(core)
        self.status = {}

    @classmethod
    def builtin_clients(cls):
        """Den Client des eigenen Home Assistant gibt es immer."""
        return [{**store.DEFAULT_CLIENT, "name": LOCAL_HA, "kind": cls.kind, "retention": "alle", "overdue_hours": 0,
                 "created_at": None}]

    @classmethod
    def reserved_names(cls):
        """``homeassistant`` ist für das eigene Home Assistant reserviert."""
        return (LOCAL_HA,)

    @classmethod
    def validate(cls, client, existing):
        """Das Token behält ein HA-Client beim Ändern."""
        if existing and existing.get("token_hash"):
            client["token_hash"] = existing["token_hash"]
        return client

    @classmethod
    def public_fields(cls, client):
        """Eigenes HA?, Token vorhanden?, Stand des Backup-Schlüssels."""
        local = is_local(client)
        return {"local": local, "has_token": local or bool(client.get("token_hash")),
                "backup_key": hakeys.status(client["name"])}

    @classmethod
    def display_title(cls, client):
        """Das eigene HA heißt ohne Anzeigenamen „Dieses Home Assistant“."""
        return tr(LOCAL_HA_TITLE) if is_local(client) else None

    def prepare(self):
        """Annahme konfigurieren, alte LAN-Einstellungen übernehmen, API starten und HA Bescheid geben."""
        haagent.configure(self.core.template, self.core.changed, self.core.client_names, self.client_names)
        moved = self.migrate_lan_settings()
        if moved:
            util.log.info(f"Adressfilter „Andere Home Assistants“ an die HA-Clients übertragen: {', '.join(moved)}.")
        haapi.configure(self.lan_open, self.client_for_token, self.remember_address)
        haapi.serve()
        haapi.announce()

    def ensure_secrets(self):
        """Token für die Supervisor-Erkennung anlegen, falls es fehlt."""
        haapi.token()

    def secrets_changed(self):
        """Neue Geheimnisse (Tresor getauscht): Token sicherstellen und HA neu Bescheid geben."""
        haapi.token()
        haapi.announce()

    def refresh(self):
        """Stand der HA-Backups neu lesen."""
        try:
            self.status = haagent.status()
        except Exception as e:
            util.log.warning(f"Status HA-Backups: {e}")

    def view(self):
        """Stand der HA-Backups und laufende Annahmen."""
        return {**(self.status or {}), "receiving": haagent.receiving()}

    def client_status(self, client, entry):
        """Zustand eines HA-Clients: wartende Backups im Puffer, laufende Annahme oder Übernahme."""
        ha = self.view()
        name = client["name"]
        own = (ha.get("per_client") or {}).get(name) or {}
        receiving = next((r for r in ha.get("receiving") or [] if r.get("client") == name), None)
        importing = ha.get("importing") or {}
        entry["buffered"] = None
        entry["ha"] = {"pending": own.get("pending", 0), "backups": own.get("backups", 0),
                       "importing": importing.get("client", LOCAL_HA) == name if importing else False}
        entry["transferring"] = bool(entry["ha"]["importing"] and not importing.get("waiting"))
        if receiving:
            entry["active"] = {"state": "sichert", "since": receiving.get("since"), "bytes": receiving.get("bytes"),
                               "size": receiving.get("size"), "mode": "puffer"}
        if own.get("pending"):
            entry["buffered"] = {"archives": own["pending"], "checkpoints": 0, "bytes": 0, "names": []}
        pending_date = util.parse_time(own.get("last_backup")) if own.get("pending") else None
        last_in_repo = util.parse_time(entry["last_backup"]) if entry["last_backup"] else None
        if pending_date and (not last_in_repo or pending_date > last_in_repo):
            entry.update(last_backup=util.iso(pending_date), last_buffered=True,
                         state="ok" if entry["state"] == "leer" else entry["state"])
        return True

    def describe_archive(self, archive):
        """Name des HA-Backups zum Archiv."""
        info = hatar.decode_comment(archive.get("comment")) if haagent.is_ha_client(archive.get("client")) else None
        return {"ha_name": info["meta"].get("name")} if info else {}

    def client_names(self):
        """Namen aller HA-Clients (samt ``homeassistant``)."""
        return [c["name"] for c in self.core.clients(self.kind)]

    def remote_clients(self):
        """HA-Clients auf anderen Geräten (alle außer ``homeassistant``)."""
        return [c for c in self.core.clients(self.kind) if not is_local(c)]

    def lan_open(self):
        """Nimmt die App HA-Backups aus dem LAN an? Ja, sobald es einen HA-Client auf einem anderen Gerät gibt."""
        return bool(self.remote_clients())

    def client_for_token(self, token):
        """HA-Client (außer ``homeassistant``), dessen Token das ist, sonst None."""
        if not token:
            return None
        wanted = store.hash_token(token)
        return next((c for c in self.core.clients(self.kind) if c.get("token_hash")
                     and hmac.compare_digest(c["token_hash"], wanted)), None)

    def remember_address(self, name, address):
        """Erkannte Adresse eines HA-Clients festhalten (Modus „erkannt“, beim ersten Kontakt)."""
        def detected(client):
            if store.allowed_mode(client) != store.ALLOWED_DETECTED or client.get("allowed_from"):
                return None
            return {**client, "allowed_from": address}
        return self.core.store.modify(name, detected) is not None

    def migrate_lan_settings(self):
        """Bis 0.5.9: „Andere Home Assistants“ mit globalem Adressfilter; der Filter geht an die HA-Clients ohne eigenen."""
        legacy = self.core.store.take_settings(LEGACY_LAN_SETTINGS)
        legacy_from = str(legacy.get("ha_lan_from") or "").replace(" ", "")
        if not legacy_from:
            return []
        moved = []
        for client in self.remote_clients():
            if not client.get("allowed_from"):
                self.core.store.modify(client["name"], lambda c: {**c, "allowed_from": legacy_from,
                                                                   "allowed_mode": store.ALLOWED_RANGE})
                moved.append(client["name"])
        return moved

    def new_token(self, name):
        """Neues Token für einen HA-Client (das alte gilt danach nicht mehr); liefert es im Klartext."""
        if name == LOCAL_HA:
            raise store.ValidationError(tr("Das Token des eigenen Home Assistant kommt über die Erkennung und bleibt."))
        token = secrets.token_urlsafe(32)
        if self.core.store.modify(name, lambda c: {**c, "token_hash": store.hash_token(token)}, self.kind) is None:
            raise store.ValidationError(tr("„{name}“ ist kein Home-Assistant-Client.", name=name))
        return token

    def on_created(self, client):
        """Neuer HA-Client bekommt gleich sein Token."""
        return self.new_token(client["name"])

    def setup_info(self, client, secret=None):
        """Einrichtung eines HA-Clients: Adresse, Port und (nur direkt nach dem Erzeugen) das Token."""
        if is_local(client):
            lines = [tr("Das eigene Home Assistant richtet sich über die Erkennung selbst ein:"),
                     tr("Einstellungen → Geräte & Dienste → „Borg Server“ (entdeckt) → Hinzufügen.")]
            return {"script": "\n".join(lines), "token": None}
        lan_port = self.core.lan_port(haapi.PORT)
        lines = [tr("Im anderen Home Assistant:"),
                 tr("1. Ordner custom_components/borg_server aus dem Repo nach /config/custom_components kopieren, "
                 "HA neu starten."),
                 tr("2. Einstellungen → Geräte & Dienste → Integration hinzufügen → „Borg Server“:"),
                 f"   Host:  {self.core.lan_host()}",
                 f"   Port:  {lan_port or '<erst unter Clients → Bearbeiten → Verbindung den Port festlegen>'}",
                 f"   Token: {secret or '<nur direkt nach dem Erzeugen sichtbar; sonst „Neues Token“>'}",
                 tr("3. Einstellungen → System → Backups: Speicherort „Borg Server“ wählen. Verschlüsselung an lassen"),
                 tr("   und hier beim Client unter „Backup-Schlüssel“ den Verschlüsselungsschlüssel dieses HA hinterlegen.")]
        return {"script": "\n".join(lines), "token": secret}

    def routes(self):
        """Neues Token, Backup-Schlüssel setzen/entfernen, Verbindungsdaten für die Integration."""
        return (
            Route("POST", ("clients", "*", "token"), self._new_token),
            Route("POST", ("clients", "*", "backup-key"), self._set_backup_key),
            Route("DELETE", ("clients", "*", "backup-key"), self._remove_backup_keys),
            Route("GET", ("ha-agent",), self._agent_info),
        )

    def _new_token(self, request):
        name = request.params[0]
        self.core.existing_client(name)
        token = self.new_token(name)
        util.log.info(f"Neues Token für Home-Assistant-Client '{name}' erzeugt (das alte gilt nicht mehr).")
        return self.core.client_view(self.core.client(name), token)

    def _ha_client(self, name):
        return self.core.existing_client(name, self.kind, tr("Nur Home-Assistant-Clients haben einen Backup-Schlüssel."))

    def _set_backup_key(self, request):
        name = request.params[0]
        self._ha_client(name)
        hakeys.add(name, request.body.get("key", ""))
        util.log.info(f"HA-Backup-Schlüssel für '{name}' hinterlegt; neue Backups werden damit entschlüsselt.")
        return self.core.client_view(self.core.client(name))

    def _remove_backup_keys(self, request):
        name = request.params[0]
        self._ha_client(name)
        hakeys.remove(name)
        util.log.info(f"HA-Backup-Schlüssel für '{name}' entfernt.")
        return self.core.client_view(self.core.client(name))

    def _agent_info(self, request):
        info = supervisor.self_info()
        return {"host": info.get("hostname"), "port": haapi.PORT, "token": haapi.token(),
                "lan_port": self.core.lan_port(haapi.PORT), "lan_hosts": supervisor.host_addresses(),
                "client_host": self.core.store.settings().get("client_host") or ""}
