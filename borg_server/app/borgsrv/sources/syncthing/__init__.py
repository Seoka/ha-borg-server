# SPDX-License-Identifier: GPL-3.0-or-later
"""Herkunftsart Syncthing: ein Gerät schickt seine Dateien in den Eingang, die App sichert ihn als Archiv.

Module: ``syncthing`` (Syncthing in der App steuern), ``inbox`` (Eingang abgleichen und archivieren),
``whatsapp`` (WhatsApp-Backups ent- und verschlüsseln), ``whatsappkeys`` (deren Schlüssel im Tresor).
"""

import re
import secrets
import subprocess

from ... import store, util
from ...core import ApiError, RawResponse
from ...i18n import tr, tr_later
from ..base import Download, Route, Source
from . import inbox, syncthing, whatsapp, whatsappkeys

DEVICE_ID_RE = re.compile(r"^[A-Z2-7]{7}(-[A-Z2-7]{7}){7}$")


def _validated_device_id(value):
    device_id = str(value or "").strip()
    if device_id and not DEVICE_ID_RE.match(device_id):
        raise store.ValidationError(tr("Geräte-ID: wie in Syncthing angezeigt (8 Gruppen zu je 7 Zeichen)."))
    return device_id


def _check_whatsapp_download(archive):
    if not archive.get("client"):
        raise store.ValidationError(tr("Das Archiv gehört zu keinem Gerät."))


def _check_own_key_download(archive):
    _check_whatsapp_download(archive)
    if not whatsappkeys.keys(archive["client"]):
        raise store.ValidationError(tr("Für dieses Gerät ist kein WhatsApp-Schlüssel hinterlegt."))


def _zip_whatsapp(archive, tmp, out, extract, convert):
    extract()
    if not convert(tmp):
        raise store.ValidationError(tr("In diesem Archiv liegt kein entschlüsseltes WhatsApp-Backup; es lässt sich so, "
                                       "wie es ist, als zip oder tar.gz laden."))
    r = subprocess.run([util.SEVENZIP, "a", "-bd", "-y", "-snl", "-tzip", out, "."], cwd=tmp, capture_output=True,
                       text=True, timeout=48 * 3600)
    if r.returncode not in (0, 1):
        raise RuntimeError(f"zip packen: {(r.stderr or r.stdout).strip()[-300:]}")


def _build_own_key_download(archive, tmp, out, extract):
    key = whatsappkeys.keys(archive["client"])[0]
    _zip_whatsapp(archive, tmp, out, extract, lambda root: whatsapp.encrypt_tree(root, key))


def _build_new_key_download(archive, tmp, out, extract):
    key = secrets.token_bytes(32)
    _zip_whatsapp(archive, tmp, out, extract, lambda root: whatsapp.encrypt_tree(root, key))
    return " ".join(key.hex()[i:i + 4] for i in range(0, 64, 4))


def _build_plain_download(archive, tmp, out, extract):
    _zip_whatsapp(archive, tmp, out, extract, whatsapp.drop_headers)


class SyncthingSource(Source):
    """Geräte mit Syncthing, die ihre Ordner „Nur senden“ mit diesem Server teilen."""

    kind = "sync"
    label = tr_later("Syncthing")
    display_label = tr_later("Handy/Gerät (Syncthing)")
    option_label = tr_later("Handy/Gerät (Syncthing: Android, Windows, macOS, Linux)")
    badge = tr_later("Syncthing")
    add_text = (tr_later("Handy (Android), Windows-Rechner oder Mac ohne borg: Das Gerät schickt Ordner mit Syncthing hierher, "
                "die App sichert sie als Archiv. Die Aufbewahrung regelt die App."))
    port_example = 22000
    port_question = tr_later("für Syncthing-Geräte")
    port_after = tr_later("In bereits gekoppelten Geräten die Adresse dieses Servers anpassen.")
    port_note = (tr_later("Dafür braucht die App einen Port im LAN, über den sich die Geräte mit Syncthing verbinden "
                 "(üblich: 22000)."))
    port_lost = (tr_later("Kein Port für Syncthing festgelegt: das Gerät erreicht die App nicht. Unter „Client hinzufügen“ → "
                 "Handy/Gerät festlegen."))
    no_key_message = tr_later("Ein Syncthing-Client hat keinen SSH-Schlüssel, sondern eine Geräte-ID.")
    container_port = syncthing.CONTAINER_PORT
    port_route = "sync-port"
    port_state_key = "sync_port"
    port_purpose = "Syncthing-Geräte"
    port_missing = tr_later("Für Syncthing-Geräte erst den Port festlegen (Client hinzufügen → Syncthing).")
    status_key = "sync"
    downloads = {
        "whatsapp": Download("-whatsapp", "zip", 3, _check_own_key_download, _build_own_key_download,
                             tr_later("WhatsApp mit deinem Schlüssel (.zip, zum Wiederherstellen)")),
        "whatsapp-newkey": Download("-whatsapp-neuer-schluessel", "zip", 3, _check_whatsapp_download,
                                    _build_new_key_download,
                                    tr_later("WhatsApp mit neuem Schlüssel (.zip, Wiederherstellen nicht erprobt)"),
                                    tr_later("Neuer Schlüssel des WhatsApp-Backups. Ob WhatsApp damit wiederherstellt, "
                                             "ist nicht erprobt. Er wird nur jetzt angezeigt:")),
        "whatsapp-plain": Download("-whatsapp-unverschluesselt", "zip", 3, _check_whatsapp_download,
                                   _build_plain_download,
                                   tr_later("WhatsApp unverschlüsselt (.zip, zum Lesen am PC)")),
    }

    def __init__(self, core):
        super().__init__(core)
        self.inbox = inbox.Inbox(core)

    @classmethod
    def validate(cls, client, existing):
        """Geräte-ID prüfen (leer, solange kein Gerät zugeordnet ist)."""
        client["device_id"] = _validated_device_id(client.get("device_id"))
        return client

    @classmethod
    def check_conflicts(cls, client, others):
        """Ein Gerät gehört zu genau einem Client."""
        owner = next((x["name"] for x in others if x.get("kind") == cls.kind
                      and client["device_id"] and x.get("device_id") == client["device_id"]), None)
        if owner:
            raise store.ValidationError(tr("Dieses Gerät gehört schon zu „{owner}“.", owner=owner))

    @classmethod
    def public_fields(cls, client):
        """Geräte-ID (leer ohne Gerät) und ob ein WhatsApp-Schlüssel hinterlegt ist."""
        return {"device_id": client.get("device_id") or "", "whatsapp_key": whatsappkeys.status(client["name"])}

    @classmethod
    def on_removing(cls, client):
        """WhatsApp-Schlüssel des Clients aus dem Tresor löschen."""
        whatsappkeys.remove(client["name"])

    def address(self):
        """Adresse, die ein Gerät in Syncthing für diesen Server einträgt (tcp://host:port), oder None ohne Port."""
        port = self.core.lan_port(syncthing.CONTAINER_PORT)
        return f"tcp://{self.core.lan_host()}:{port}" if port else None

    def setup_info(self, client, secret=None):
        """Einrichtung eines Syncthing-Geräts: Geräte-ID und Adresse dieses Servers, Schritte auf dem Gerät."""
        server_id = self.inbox.syncthing.device_id()
        address = self.address()
        lines = [
            tr("Auf dem Gerät in Syncthing:"),
            tr("1. Gerät hinzufügen: Geräte-ID dieses Servers (QR-Code scannen oder eintragen)"),
            f"   {server_id or '<erscheint, sobald Syncthing läuft>'}",
            f"   Adresse: {address or '<erst den Port festlegen>'}",
            tr("2. Hier in der App das Gerät übernehmen, sobald es sich meldet."),
            tr("3. Ordner (z. B. Kamera, Dokumente) als „Nur senden“ mit diesem Server teilen."),
            tr("   Die App nimmt geteilte Ordner selbst an und sichert sie nach dem Abgleich als Archiv."),
        ]
        return {"script": "\n".join(lines), "server_id": server_id, "address": address}

    def on_deleted(self, client):
        """Eingang des Clients löschen (die Archive bleiben)."""
        if util.is_mounted() and syncthing.remove_inbox(client["name"]):
            return tr("[{name}] Syncthing-Eingang gelöscht.", name=client['name'])
        return None

    def start(self, stopping):
        """Eingang im Hintergrund abgleichen und sichern."""
        self.inbox.start(stopping)

    def stop(self):
        """Syncthing beenden (zum Aushängen oder Formatieren der Platte)."""
        self.inbox.stop()

    def wake(self):
        """Sofort einen Durchlauf machen."""
        self.inbox.wake.set()

    def secrets_changed(self):
        """Neuer Geräteschlüssel: Syncthing neu starten."""
        self.inbox.stop()
        self.inbox.wake.set()

    def view(self):
        """Server-ID, gemeldete Geräte und Zustand je Client."""
        return self.inbox.view()

    def pair_device(self, name, device_id):
        """Gerät (Syncthing-Geräte-ID, leer = keins) einem Syncthing-Client zuordnen; liefert den Client."""
        client = self.core.client(name, self.kind)
        if not client:
            raise store.ValidationError(tr("„{name}“ ist kein Syncthing-Client.", name=name))
        return self.core.store.upsert({**client, "device_id": device_id}, original_name=name)

    def routes(self):
        """Gerät zuordnen, WhatsApp-Schlüssel setzen/entfernen und QR-Code der Server-ID."""
        return (
            Route("POST", ("clients", "*", "device"), self._pair_device),
            Route("POST", ("clients", "*", "whatsapp-key"), self._set_whatsapp_key),
            Route("DELETE", ("clients", "*", "whatsapp-key"), self._remove_whatsapp_keys),
            Route("GET", ("sync", "qr"), self._qr),
        )

    def _pair_device(self, request):
        name = request.params[0]
        raw = request.body.get("device_id") or ""
        try:
            device_id = syncthing.normalized_device_id(raw) if raw else ""
        except ValueError as e:
            raise ApiError(400, str(e)) from e
        client = self.pair_device(name, device_id)
        self.core.clients_changed()
        util.log.info(f"[{name}] Syncthing-Gerät {'zugeordnet: ' + device_id if device_id else 'entfernt'}.")
        return self.core.client_view(client)

    def _sync_client(self, name):
        return self.core.existing_client(name, self.kind, tr("Nur Syncthing-Clients haben einen WhatsApp-Schlüssel."))

    def _set_whatsapp_key(self, request):
        name = request.params[0]
        self._sync_client(name)
        whatsappkeys.add(name, request.body.get("key"))
        util.log.info(f"[{name}] WhatsApp-Schlüssel hinterlegt; neue Archive enthalten die Backups entschlüsselt.")
        return self.core.client_view(self.core.client(name))

    def _remove_whatsapp_keys(self, request):
        name = request.params[0]
        self._sync_client(name)
        whatsappkeys.remove(name)
        util.log.info(f"[{name}] WhatsApp-Schlüssel entfernt.")
        return self.core.client_view(self.core.client(name))

    def _qr(self, request):
        server_id = self.inbox.syncthing.device_id()
        if not server_id:
            raise ApiError(503, tr("Syncthing läuft noch nicht."))
        try:
            return RawResponse(self.inbox.syncthing.qr_png(server_id), "image/png")
        except syncthing.SyncthingError as e:
            raise ApiError(502, str(e)) from e
