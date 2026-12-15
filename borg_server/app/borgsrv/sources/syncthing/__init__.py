# SPDX-License-Identifier: GPL-3.0-or-later
"""Herkunftsart Syncthing: ein Gerät schickt seine Dateien in den Eingang, die App sichert ihn als Archiv.

Module: ``syncthing`` (Syncthing in der App steuern), ``inbox`` (Eingang abgleichen und archivieren).
"""

import re

from ... import store, util
from ...core import ApiError, RawResponse
from ..base import Route, Source
from . import inbox, syncthing

DEVICE_ID_RE = re.compile(r"^[A-Z2-7]{7}(-[A-Z2-7]{7}){7}$")


def _validated_device_id(value):
    device_id = str(value or "").strip()
    if device_id and not DEVICE_ID_RE.match(device_id):
        raise store.ValidationError("Geräte-ID: wie in Syncthing angezeigt (8 Gruppen zu je 7 Zeichen).")
    return device_id


class SyncthingSource(Source):
    """Geräte mit Syncthing, die ihre Ordner „Nur senden“ mit diesem Server teilen."""

    kind = "sync"
    label = "Syncthing"
    display_label = "Handy/Gerät (Syncthing)"
    option_label = "Handy/Gerät (Syncthing: Android, Windows, macOS, Linux)"
    badge = "Syncthing"
    add_text = ("Handy (Android), Windows-Rechner oder Mac ohne borg: Das Gerät schickt Ordner mit Syncthing hierher, "
                "die App sichert sie als Archiv. Die Aufbewahrung regelt die App.")
    port_example = 22000
    port_question = "für Syncthing-Geräte"
    port_after = "In bereits gekoppelten Geräten die Adresse dieses Servers anpassen."
    port_note = ("Dafür braucht die App einen Port im LAN, über den sich die Geräte mit Syncthing verbinden "
                 "(üblich: 22000).")
    port_lost = ("Kein Port für Syncthing festgelegt: das Gerät erreicht die App nicht. Unter „Client hinzufügen“ → "
                 "Handy/Gerät festlegen.")
    no_key_message = "Ein Syncthing-Client hat keinen SSH-Schlüssel, sondern eine Geräte-ID."
    container_port = syncthing.CONTAINER_PORT
    port_route = "sync-port"
    port_state_key = "sync_port"
    port_purpose = "Syncthing-Geräte"
    port_missing = "Für Syncthing-Geräte erst den Port festlegen (Client hinzufügen → Syncthing)."
    status_key = "sync"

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
            raise store.ValidationError(f"Dieses Gerät gehört schon zu „{owner}“.")

    @classmethod
    def public_fields(cls, client):
        """Geräte-ID (leer ohne Gerät)."""
        return {"device_id": client.get("device_id") or ""}

    def address(self):
        """Adresse, die ein Gerät in Syncthing für diesen Server einträgt (tcp://host:port), oder None ohne Port."""
        port = self.core.lan_port(syncthing.CONTAINER_PORT)
        return f"tcp://{self.core.lan_host()}:{port}" if port else None

    def setup_info(self, client, secret=None):
        """Einrichtung eines Syncthing-Geräts: Geräte-ID und Adresse dieses Servers, Schritte auf dem Gerät."""
        server_id = self.inbox.syncthing.device_id()
        address = self.address()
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

    def on_deleted(self, client):
        """Eingang des Clients löschen (die Archive bleiben)."""
        if util.is_mounted() and syncthing.remove_inbox(client["name"]):
            return f"[{client['name']}] Syncthing-Eingang gelöscht."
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
            raise store.ValidationError(f"„{name}“ ist kein Syncthing-Client.")
        return self.core.store.upsert({**client, "device_id": device_id}, original_name=name)

    def routes(self):
        """Gerät zuordnen und QR-Code der Server-ID."""
        return (
            Route("POST", ("clients", "*", "device"), self._pair_device),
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

    def _qr(self, request):
        server_id = self.inbox.syncthing.device_id()
        if not server_id:
            raise ApiError(503, "Syncthing läuft noch nicht.")
        try:
            return RawResponse(self.inbox.syncthing.qr_png(server_id), "image/png")
        except syncthing.SyncthingError as e:
            raise ApiError(502, str(e)) from e
