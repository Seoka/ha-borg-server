# SPDX-License-Identifier: GPL-3.0-or-later
"""Herkunftsart Syncthing: ein Gerät schickt seine Dateien in den Eingang, die App sichert ihn als Archiv.

Module: ``syncthing`` (Syncthing in der App steuern), ``inbox`` (Eingang abgleichen und archivieren),
``whatsapp``, ``signalbackup``, ``signalexport`` und ``threemabackup`` (Messenger-Backups ent- und verschlüsseln),
``messengerkeys`` (deren Schlüssel im Tresor).
"""

import os
import re
import secrets
import subprocess

from ... import store, util
from ...core import ApiError, RawResponse
from ...i18n import tr, tr_later
from ..base import Download, Route, Source
from . import (
    inbox,
    messengerkeys,
    signalbackup,
    signalexport,
    syncthing,
    threemabackup,
    whatsapp,
)

KEY_HINT = tr_later("leer = gespeicherter Schlüssel")
THREEMA_HINT = tr_later("leer = gespeichertes Passwort")
THREEMA_FILES = r"re:\.threema-kopf\.json$", r"re:\.lesbar\.zip$"
SIGNAL_FILES = "re:(^|/)SignalBackups/"
MESSENGER_LABELS = {"whatsapp": "WhatsApp", "signal": "Signal", "threema": "Threema"}
DEVICE_ID_RE = re.compile(r"^[A-Z2-7]{7}(-[A-Z2-7]{7}){7}$")


def _validated_device_id(value):
    device_id = str(value or "").strip()
    if device_id and not DEVICE_ID_RE.match(device_id):
        raise store.ValidationError(tr("Geräte-ID: wie in Syncthing angezeigt (8 Gruppen zu je 7 Zeichen)."))
    return device_id


def _check_messenger_download(archive):
    if not archive.get("client"):
        raise store.ValidationError(tr("Das Archiv gehört zu keinem Gerät."))


def _zip(directory, out):
    r = subprocess.run([util.SEVENZIP, "a", "-bd", "-y", "-snl", "-tzip", out, "."], cwd=directory, capture_output=True,
                       text=True, timeout=48 * 3600)
    if r.returncode not in (0, 1):
        raise RuntimeError(f"zip packen: {(r.stderr or r.stdout).strip()[-300:]}")


def _nothing_decrypted(messenger):
    return store.ValidationError(tr("In diesem Archiv liegt kein entschlüsseltes {messenger}-Backup; es lässt sich so, "
                                    "wie es ist, als zip oder tar.gz laden.", messenger=messenger))


def _own_keys(key_store, archive, entered):
    keys = [key_store.normalized(entered)] if entered else key_store.keys(archive["client"])
    if not keys:
        raise store.ValidationError(tr("Für dieses Gerät ist kein Schlüssel hinterlegt. Trag einen ein."))
    return keys


def _in_groups(key):
    return " ".join(key[i:i + 4] for i in range(0, len(key), 4))


def _whatsapp_download(tmp, out, extract, convert):
    extract()
    if not convert(tmp):
        raise _nothing_decrypted("WhatsApp")
    _zip(tmp, out)


def _build_whatsapp(archive, tmp, out, extract, entered):
    key = _own_keys(messengerkeys.WHATSAPP, archive, entered)[0]
    _whatsapp_download(tmp, out, extract, lambda root: whatsapp.encrypt_tree(root, key))


def _build_whatsapp_new_key(archive, tmp, out, extract):
    key = secrets.token_hex(32)
    _whatsapp_download(tmp, out, extract, lambda root: whatsapp.encrypt_tree(root, key))
    return _in_groups(key)


def _build_whatsapp_plain(archive, tmp, out, extract):
    _whatsapp_download(tmp, out, extract, whatsapp.drop_headers)


def _signal_download(tmp, out, extract, convert):
    extract(SIGNAL_FILES)
    if not signalbackup.encrypt_tree(tmp, convert):
        raise _nothing_decrypted("Signal")
    _zip(tmp, out)


def _build_signal(archive, tmp, out, extract, entered):
    keys = _own_keys(messengerkeys.SIGNAL, archive, entered)

    def convert(snapshot):
        try:
            signalbackup.rebuild(snapshot, keys)
        except signalbackup.SignalError:
            signalbackup.change_key(snapshot, keys[0])
    _signal_download(tmp, out, extract, convert)


def _build_signal_new_key(archive, tmp, out, extract):
    key = signalbackup.new_key()
    _signal_download(tmp, out, extract, lambda snapshot: signalbackup.change_key(snapshot, key))
    return _in_groups(key)


def _build_signal_plain(archive, tmp, out, extract):
    extract(SIGNAL_FILES)
    snapshots = signalbackup.decrypted_snapshots(tmp)
    if not snapshots:
        raise _nothing_decrypted("Signal")
    readable = os.path.join(tmp, "lesbar")
    signalexport.export(snapshots[-1], os.path.join(readable, "Signal"))
    _zip(readable, out)


def _threema_download(tmp, out, extract, convert):
    extract(*THREEMA_FILES)
    if not threemabackup.encrypt_tree(tmp, convert):
        raise _nothing_decrypted("Threema")
    _zip(tmp, out)


def _build_threema(archive, tmp, out, extract, entered):
    passwords = _own_keys(messengerkeys.THREEMA, archive, entered)
    known = [*passwords, *messengerkeys.THREEMA.keys(archive["client"])]

    def convert(base):
        try:
            threemabackup.rebuild(base, passwords)
        except threemabackup.ThreemaError:
            threemabackup.change_password(base, passwords[0], known)
    _threema_download(tmp, out, extract, convert)


def _build_threema_new_key(archive, tmp, out, extract):
    password, known = threemabackup.new_password(), messengerkeys.THREEMA.keys(archive["client"])
    _threema_download(tmp, out, extract, lambda base: threemabackup.change_password(base, password, known))
    return password


def _build_threema_plain(archive, tmp, out, extract):
    extract(*THREEMA_FILES)
    readable = os.path.join(tmp, "lesbar")
    if not threemabackup.unpack_tree(tmp, readable):
        raise _nothing_decrypted("Threema")
    _zip(readable, out)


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
        "whatsapp": Download("-whatsapp", "zip", 3, _check_messenger_download, _build_whatsapp,
                             tr_later("WhatsApp mit deinem Schlüssel (.zip, zum Wiederherstellen)"), key_hint=KEY_HINT),
        "whatsapp-newkey": Download("-whatsapp-neuer-schluessel", "zip", 3, _check_messenger_download,
                                    _build_whatsapp_new_key,
                                    tr_later("WhatsApp mit neuem Schlüssel (.zip, Wiederherstellen nicht erprobt)"),
                                    tr_later("Neuer Schlüssel des WhatsApp-Backups. Ob WhatsApp damit wiederherstellt, "
                                             "ist nicht erprobt. Er wird nur jetzt angezeigt:")),
        "whatsapp-plain": Download("-whatsapp-unverschluesselt", "zip", 3, _check_messenger_download,
                                   _build_whatsapp_plain,
                                   tr_later("WhatsApp unverschlüsselt (.zip, zum Lesen am PC)")),
        "signal": Download("-signal", "zip", 2, _check_messenger_download, _build_signal,
                           tr_later("Signal mit deinem Schlüssel (.zip, zum Wiederherstellen)"), key_hint=KEY_HINT),
        "signal-newkey": Download("-signal-neuer-schluessel", "zip", 2, _check_messenger_download,
                                  _build_signal_new_key,
                                  tr_later("Signal mit neuem Schlüssel (.zip, Wiederherstellen nicht erprobt)"),
                                  tr_later("Neuer Wiederherstellungsschlüssel des Signal-Backups. Ob Signal damit "
                                           "wiederherstellt, ist nicht erprobt. Er wird nur jetzt angezeigt:")),
        "signal-plain": Download("-signal-unverschluesselt", "zip", 3, _check_messenger_download, _build_signal_plain,
                                 tr_later("Signal unverschlüsselt (.zip, zum Lesen am PC)")),
        "threema": Download("-threema", "zip", 3, _check_messenger_download, _build_threema,
                            tr_later("Threema mit deinem Passwort (.zip, zum Wiederherstellen)"), key_hint=THREEMA_HINT),
        "threema-newkey": Download("-threema-neues-passwort", "zip", 3, _check_messenger_download,
                                   _build_threema_new_key,
                                   tr_later("Threema mit neuem Passwort (.zip, Wiederherstellen nicht erprobt)"),
                                   tr_later("Neues Passwort des Threema-Backups (mit Strichen). Ob Threema damit "
                                            "wiederherstellt, ist nicht erprobt. Es wird nur jetzt angezeigt:")),
        "threema-plain": Download("-threema-unverschluesselt", "zip", 3, _check_messenger_download,
                                  _build_threema_plain,
                                  tr_later("Threema unverschlüsselt (.zip, zum Lesen am PC)")),
    }

    def __init__(self, core):
        super().__init__(core)
        self.inbox = inbox.Inbox(core)

    @classmethod
    def validate(cls, client, existing):
        """Geräte-ID prüfen (leer, solange kein Gerät zugeordnet ist)."""
        client["device_id"] = _validated_device_id(client.get("device_id"))
        kept = (existing or {}).get(messengerkeys.KEEP_ENCRYPTED) or []
        client[messengerkeys.KEEP_ENCRYPTED] = [m for m in kept if m in messengerkeys.STORES]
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
        """Geräte-ID (leer ohne Gerät) und welche Messenger-Schlüssel hinterlegt sind."""
        return {"device_id": client.get("device_id") or "", "messengers": messengerkeys.view(client)}

    @classmethod
    def on_removing(cls, client):
        """Messenger-Schlüssel des Clients aus dem Tresor löschen."""
        for key_store in messengerkeys.STORES.values():
            key_store.remove(client["name"])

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
        """Gerät zuordnen, Messenger-Backups einstellen und QR-Code der Server-ID."""
        return (
            Route("POST", ("clients", "*", "device"), self._pair_device),
            Route("GET", ("sync", "qr"), self._qr),
            Route("POST", ("clients", "*", "messenger", "*"), self._set_messenger),
            Route("DELETE", ("clients", "*", "messenger", "*"), self._remove_messenger_keys),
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

    def _messenger(self, request):
        name, messenger = request.params
        client = self.core.existing_client(name, self.kind, tr("Nur Syncthing-Clients haben Messenger-Schlüssel."))
        if messenger not in messengerkeys.STORES:
            raise ApiError(404, tr("Diesen Messenger kennt die App nicht."))
        return client, messenger

    def _set_messenger(self, request):
        client, messenger = self._messenger(request)
        name, label = client["name"], MESSENGER_LABELS[messenger]
        if request.body.get("key"):
            messengerkeys.STORES[messenger].add(name, request.body["key"])
            util.log.info(f"[{name}] {label}-Schlüssel hinterlegt.")
        if "decrypt" in request.body:
            kept = set(client.get(messengerkeys.KEEP_ENCRYPTED) or ()) - {messenger}
            if not request.body["decrypt"]:
                kept.add(messenger)
            self.core.store.modify(name, lambda c: {**c, messengerkeys.KEEP_ENCRYPTED: sorted(kept)}, self.kind)
            util.log.info(f"[{name}] {label}-Backups {'entschlüsseln' if request.body['decrypt'] else 'bleiben verschlüsselt'}.")
        return self.core.client_view(self.core.client(name))

    def _remove_messenger_keys(self, request):
        client, messenger = self._messenger(request)
        messengerkeys.STORES[messenger].remove(client["name"])
        util.log.info(f"[{client['name']}] {MESSENGER_LABELS[messenger]}-Schlüssel entfernt.")
        return self.core.client_view(self.core.client(client["name"]))

    def _qr(self, request):
        server_id = self.inbox.syncthing.device_id()
        if not server_id:
            raise ApiError(503, tr("Syncthing läuft noch nicht."))
        try:
            return RawResponse(self.inbox.syncthing.qr_png(server_id), "image/png")
        except syncthing.SyncthingError as e:
            raise ApiError(502, str(e)) from e
