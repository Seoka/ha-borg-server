# SPDX-License-Identifier: GPL-3.0-or-later
"""64-stellige WhatsApp-Backup-Schlüssel der Syncthing-Clients.

Sie stehen nur im Tresor (``keys.kdbx``), nie in Logs, in der Oberfläche oder in der API. Ein neuer
Schlüssel ersetzt den alten nicht: Auf dem Handy liegen noch einige Tage Backups mit dem alten.
"""

import re
import threading

from ... import core, util, vault
from ...i18n import tr

KEYS_SECRET = "whatsapp_keys.json"
KEY_RE = re.compile(r"^[0-9a-f]{64}$")

_lock = threading.RLock()


def _all():
    return vault.read_json(KEYS_SECRET, {})


def keys(client_name):
    """Alle Schlüssel eines Clients als Bytes, der zuletzt hinterlegte zuerst."""
    with _lock:
        return [bytes.fromhex(e["key"]) for e in _all().get(client_name, [])]


def status(client_name):
    """Für Oberfläche und API: ob ein Schlüssel hinterlegt ist, seit wann, wie viele ältere."""
    with _lock:
        entries = _all().get(client_name, [])
    if not entries:
        return {"set": False, "since": None, "older": 0}
    return {"set": True, "since": entries[0]["added"], "older": len(entries) - 1}


def add(client_name, text):
    """Schlüssel hinterlegen; ältere bleiben für Backups, die noch mit ihnen verschlüsselt sind."""
    key = re.sub(r"[\s-]+", "", str(text or "")).lower()
    if not KEY_RE.match(key):
        raise core.ValidationError(tr("Der WhatsApp-Schlüssel besteht aus 64 Zeichen 0–9 und a–f "
                                      "(Leerzeichen sind egal)."))
    with _lock:
        data = _all()
        older = [e for e in data.get(client_name, []) if e["key"] != key]
        data[client_name] = [{"key": key, "added": util.iso(util.now())}, *older]
        vault.write_json(KEYS_SECRET, data)


def remove(client_name):
    """Alle Schlüssel eines Clients löschen."""
    with _lock:
        data = _all()
        if data.pop(client_name, None) is not None:
            vault.write_json(KEYS_SECRET, data)
