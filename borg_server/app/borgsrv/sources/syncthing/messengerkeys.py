# SPDX-License-Identifier: GPL-3.0-or-later
"""Backup-Schlüssel der Messenger auf einem Syncthing-Client (WhatsApp, Signal, Threema).

Sie stehen nur im Tresor (``keys.kdbx``), nie in Logs, in der Oberfläche oder in der API. Ein neuer
Schlüssel ersetzt den alten nicht: Ältere Backups sind noch mit dem alten verschlüsselt.
"""

import re
import threading

from ... import core, util, vault
from ...i18n import tr

THREEMA_MIN_LENGTH = 6
_lock = threading.RLock()


class KeyStore:
    """Schlüssel eines Messengers je Client; ``normalized`` prüft die Eingabe und liefert die Schreibweise im Tresor."""

    def __init__(self, secret, normalized):
        self.secret = secret
        self.normalized = normalized

    def _all(self):
        return vault.read_json(self.secret, {})

    def keys(self, client_name):
        """Alle Schlüssel eines Clients, der zuletzt hinterlegte zuerst."""
        with _lock:
            return [e["key"] for e in self._all().get(client_name, [])]

    def status(self, client_name):
        """Für Oberfläche und API: ob ein Schlüssel hinterlegt ist, seit wann, wie viele ältere."""
        with _lock:
            entries = self._all().get(client_name, [])
        if not entries:
            return {"set": False, "since": None, "older": 0}
        return {"set": True, "since": entries[0]["added"], "older": len(entries) - 1}

    def add(self, client_name, text):
        """Schlüssel hinterlegen; ältere bleiben für Backups, die noch mit ihnen verschlüsselt sind."""
        key = self.normalized(str(text or ""))
        with _lock:
            data = self._all()
            older = [e for e in data.get(client_name, []) if e["key"] != key]
            data[client_name] = [{"key": key, "added": util.iso(util.now())}, *older]
            vault.write_json(self.secret, data)

    def remove(self, client_name):
        """Alle Schlüssel eines Clients löschen."""
        with _lock:
            data = self._all()
            if data.pop(client_name, None) is not None:
                vault.write_json(self.secret, data)


def _whatsapp_key(text):
    key = re.sub(r"[\s-]+", "", text).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        raise core.ValidationError(tr("Der WhatsApp-Schlüssel besteht aus 64 Zeichen 0–9 und a–f "
                                      "(Leerzeichen sind egal)."))
    return key


def _signal_key(text):
    key = re.sub(r"[\s-]+", "", text).lower().replace("#", "o").replace("=", "0")
    if not re.fullmatch(r"[0-9a-z]{64}", key):
        raise core.ValidationError(tr("Der Wiederherstellungsschlüssel von Signal besteht aus 64 Zeichen "
                                      "(Leerzeichen und Groß-/Kleinschreibung sind egal)."))
    return key


def _threema_password(text):
    password = text.strip("\r\n")
    if len(password) < THREEMA_MIN_LENGTH:
        raise core.ValidationError(tr("Das Passwort eines Threema-Daten-Backups hat mindestens {count} Zeichen.",
                                      count=THREEMA_MIN_LENGTH))
    return password


WHATSAPP = KeyStore("whatsapp_keys.json", _whatsapp_key)
SIGNAL = KeyStore("signal_keys.json", _signal_key)
THREEMA = KeyStore("threema_keys.json", _threema_password)
STORES = {"whatsapp": WHATSAPP, "signal": SIGNAL, "threema": THREEMA}
KEEP_ENCRYPTED = "keep_encrypted"


def active_keys(client, messenger):
    """Schlüssel zum Entschlüsseln vor dem Archivieren; leer, wenn die Backups verschlüsselt bleiben sollen."""
    if messenger in (client.get(KEEP_ENCRYPTED) or ()):
        return []
    return STORES[messenger].keys(client["name"])


def view(client):
    """Je Messenger für die Oberfläche: Stand des Schlüssels und ob die App vor dem Speichern entschlüsseln soll."""
    kept = client.get(KEEP_ENCRYPTED) or ()
    return {messenger: {**key_store.status(client["name"]), "decrypt": messenger not in kept}
            for messenger, key_store in STORES.items()}
