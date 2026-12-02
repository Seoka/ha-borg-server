# SPDX-License-Identifier: GPL-3.0-or-later
"""Das Manifest des Repos (Liste der Archive) lesen und schreiben; gemeinsam für Wächter und Übertragung."""

import datetime as dt
import hashlib

from borg.helpers import StableDict, msgpack
from borg.helpers.manifest import Manifest
from borg.item import ManifestItem

MANIFEST_ID = Manifest.MANIFEST_ID
ISO = "%Y-%m-%dT%H:%M:%S.%f"


def as_text(v):
    """bytes aus borgs Metadaten als str (str bleibt, wie es ist)."""
    return v.decode() if isinstance(v, bytes) else v


def read(repository, key):
    """Manifest des Repos lesen."""
    data = key.decrypt(None, repository.get(MANIFEST_ID))
    d, _ = key.unpack_and_verify_manifest(data)
    return ManifestItem(internal_dict=d)


def pack(key, archives, timestamp, config, item_keys, deterministic=False):
    """Manifest packen; ``deterministic``: gleicher Inhalt ergibt gleiche Bytes (fürs Manifest an den Client)."""
    m = ManifestItem(version=1, archives=StableDict(archives), timestamp=timestamp, config=StableDict(config),
                     item_keys=tuple(sorted({as_text(k) for k in item_keys})))
    d = m.as_dict()
    salt = hashlib.sha512(msgpack.packb(d)).digest() if deterministic else None
    return key.encrypt(key.pack_and_authenticate_metadata(d, salt=salt))


def later_stamp(real_ts, wanted=None):
    """Zeitstempel für ein neues Manifest: nie älter als das bisherige."""
    nxt = (dt.datetime.strptime(real_ts, ISO) + dt.timedelta(microseconds=1)).strftime(ISO)
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).strftime(ISO)
    return max(nxt, now, wanted or "")


def archive_entry(entry):
    """Archiv im Puffer-Format ({"id": hex, "time": str}) als Eintrag im Manifest."""
    return {b"id": bytes.fromhex(entry["id"]), b"time": entry["time"].encode()}
