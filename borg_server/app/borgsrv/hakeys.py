# SPDX-License-Identifier: GPL-3.0-or-later
"""Backup-Schlüssel der Home-Assistant-Clients.

Ist in Home Assistant für den Speicherort „Borg Server“ die Verschlüsselung an,
kommen die Backups verschlüsselt an (SecureTar). Mit dem hier hinterlegten
Schlüssel entschlüsselt die App sie beim Übernehmen ins Repo, damit Borg
deduplizieren kann, und verschlüsselt sie beim Zurückbauen wieder.

Die Schlüssel stehen nur in ``/data/ha_backup_keys.json`` (Rechte 0600, mit der
Identität auf die Platte gespiegelt), nie in Logs, in der Oberfläche oder in der
API. Ein neuer Schlüssel ersetzt den alten nicht: ältere Backups brauchen ihren
Schlüssel weiter zum Zurückbauen. Erkannt wird ein Schlüssel am Fingerabdruck.
"""

import hashlib
import os
import threading

from . import store, util

KEYS_FILE = os.path.join(util.DATA_DIR, "ha_backup_keys.json")
MAX_LENGTH = 256
FINGERPRINT_DOMAIN = b"borg-server/ha-backup-key\0"

_lock = threading.RLock()


class InvalidKey(store.ValidationError):
    """Eingegebener Schlüssel ist ungültig; die Meldung ist für den Nutzer gedacht."""


def fingerprint(key):
    """Kurzer Fingerabdruck eines Schlüssels (verrät den Schlüssel nicht)."""
    return hashlib.sha256(FINGERPRINT_DOMAIN + key.encode()).hexdigest()[:16]


def _all():
    return util.read_json(KEYS_FILE, {})


def _entries(client):
    return _all().get(client, [])


def keys(client):
    """Alle Schlüssel eines HA-Clients, der zuletzt hinterlegte zuerst."""
    with _lock:
        return [e["key"] for e in _entries(client)]


def status(client):
    """Für Oberfläche und API: ob ein Schlüssel hinterlegt ist, seit wann, wie viele ältere."""
    with _lock:
        entries = _entries(client)
    if not entries:
        return {"set": False, "since": None, "older": 0}
    return {"set": True, "since": entries[0].get("added"), "older": len(entries) - 1}


def _validated(key):
    key = (key or "").strip()
    if not key:
        raise InvalidKey("Bitte den Schlüssel eintragen.")
    if len(key) > MAX_LENGTH:
        raise InvalidKey(f"Der Schlüssel ist zu lang (höchstens {MAX_LENGTH} Zeichen).")
    if any(ord(ch) < 32 for ch in key):
        raise InvalidKey("Der Schlüssel enthält Steuerzeichen.")
    return key


def add(client, key):
    """Schlüssel hinterlegen; er gilt ab jetzt als aktueller, ältere bleiben für ältere Backups."""
    key = _validated(key)
    with _lock:
        data = _all()
        older = [e for e in data.get(client, []) if e["key"] != key]
        data[client] = [{"key": key, "fingerprint": fingerprint(key), "added": util.iso(util.now())}] + older
        _save(data)
    return status(client)


def remove(client):
    """Alle Schlüssel eines HA-Clients löschen."""
    with _lock:
        data = _all()
        if data.pop(client, None) is None:
            return status(client)
        _save(data)
    return status(client)


def _save(data):
    util.write_json(KEYS_FILE, {client: entries for client, entries in data.items() if entries})
    store.mirror()
