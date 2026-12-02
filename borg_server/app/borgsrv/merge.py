# SPDX-License-Identifier: GPL-3.0-or-later
"""Gepufferte Client-Stände ins Repo übertragen (läuft als borg).

Wird von der App aufgerufen, sobald das Repo frei ist und der Client gerade
nicht sichert (``python3 -m borgsrv.merge --client NAME``), und vom Wächter
selbst, wenn sein Puffer voll ist und er danach direkt ins Repo weiterschreibt.
"""

import argparse
import datetime as dt
import hashlib
import json
import sys

from borg.crypto.key import PlaintextKey
from borg.helpers import StableDict, msgpack
from borg.helpers.manifest import Manifest
from borg.item import ManifestItem
from borg.logger import setup_logging
from borg.repository import Repository

from . import buffer

MANIFEST_ID = Manifest.MANIFEST_ID
ISO = "%Y-%m-%dT%H:%M:%S.%f"
LOCK_WAIT = 12 * 3600


class MergeConflict(Exception):
    pass


def _s(v):
    return v.decode() if isinstance(v, bytes) else v


def read_manifest(repository, key):
    data = key.decrypt(None, repository.get(MANIFEST_ID))
    d, _ = key.unpack_and_verify_manifest(data)
    return ManifestItem(internal_dict=d)


def pack_manifest(key, archives, timestamp, config, item_keys, deterministic=False):
    m = ManifestItem(version=1, archives=StableDict(archives), timestamp=timestamp, config=StableDict(config),
                     item_keys=tuple(sorted({_s(k) for k in item_keys})))
    d = m.as_dict()
    salt = hashlib.sha512(msgpack.packb(d)).digest() if deterministic else None
    return key.encrypt(key.pack_and_authenticate_metadata(d, salt=salt))


def later_stamp(real_ts, wanted=None):
    """Zeitstempel für ein neues Manifest: nie älter als das bisherige."""
    nxt = (dt.datetime.strptime(real_ts, ISO) + dt.timedelta(microseconds=1)).strftime(ISO)
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).strftime(ISO)
    return max(nxt, now, wanted or "")


def merge_into(repository, key, buf, metas, extra_objects=None, keep_renamed_originals=False):
    """Objekte und Archive der Einheiten in die offene Transaktion von ``repository`` schreiben.

    Committet nicht. Gibt die übernommenen Archivnamen zurück. Originale umbenannter
    Archive (``orphans``) braucht nur die laufende Sitzung; sie werden übersprungen,
    außer mit ``keep_renamed_originals`` (die Sitzung läuft noch und liest sie evtl.).
    """
    real = read_manifest(repository, key)
    archives = dict(real.archives)
    keys = set(real.get("item_keys", ()))
    added = []
    copied = 0
    stamp = ""
    for m in metas:
        u = buffer.ObjectUnit(buf, m["uid"])
        skip = set() if keep_renamed_originals else {bytes.fromhex(h) for h in u.data.get("orphans", [])}
        for id, loc in u.committed.items():
            if id not in repository and id not in skip:
                repository.put(id, buffer.read_record(buf, *loc))
                copied += loc[2]
        for name, a in sorted(u.data.get("adds", {}).items()):
            aid = bytes.fromhex(a["id"])
            cur = archives.get(name.encode())
            if cur is not None and cur[b"id"] != aid:
                raise MergeConflict(f"Archivname {name} ist im Repo schon vergeben.")
            archives[name.encode()] = {b"id": aid, b"time": a["time"].encode()}
            added.append(name)
        for name in u.data.get("removes", []):
            archives.pop(name.encode(), None)
        keys |= set(u.data.get("item_keys", []))
        stamp = max(stamp, u.data.get("timestamp", ""))
    for id, data in (extra_objects or {}).items():
        if id not in repository:
            repository.put(id, data)
            copied += len(data)
    repository.put(MANIFEST_ID, pack_manifest(key, archives, later_stamp(real.timestamp, stamp), real.config, keys))
    return added, copied


def mergeable(buf, client):
    """Einheiten eines Clients zum Übertragen und leere Reste (nur mit gehaltener Client-Sperre aufrufen).

    Weil der Aufrufer die Client-Sperre hält, läuft keine Sitzung dieses Clients:
    auch eine noch „offene“ Einheit ist verwaist.
    """
    out, dead = [], []
    for m in buf.units():
        if m.get("type") != "session" or m.get("client") != client:
            continue
        if m.get("commits", 0) > 0:
            out.append(m)
        else:
            dead.append(m)
    return out, dead


def run(cfg, client):
    buf = buffer.Buffer.from_config(cfg)
    metas, dead = mergeable(buf, client)
    for m in dead:
        buf.remove_unit(m["uid"])
    if not metas:
        return {"client": client, "units": 0, "archives": [], "bytes": 0}
    key = PlaintextKey(None)
    with Repository(cfg["repo"], create=False, exclusive=True, lock=True, lock_wait=LOCK_WAIT,
                    append_only=True) as repository:
        added, copied = merge_into(repository, key, buf, metas)
        repository.commit(compact=False)
    for m in metas:
        buf.remove_unit(m["uid"])
    buf.close()
    return {"client": client, "units": len(metas), "archives": added, "bytes": copied}


def main():
    ap = argparse.ArgumentParser(prog="borgsrv-merge")
    ap.add_argument("--client", required=True)
    ap.add_argument("--config", required=True)
    args = ap.parse_args()
    setup_logging(level="warning")
    with open(args.config, encoding="utf-8") as f:
        cfg = json.load(f)
    try:
        res = run(cfg, args.client)
    except MergeConflict as e:
        print(json.dumps({"error": str(e)}))
        return 3
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
