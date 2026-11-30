"""``borg serve`` mit Wächter für das gemeinsame Repo.

Läuft als erzwungenes SSH-Kommando je Client (siehe authorized_keys). Alle
Clients schreiben in dasselbe unverschlüsselte Repo; der Wächter sorgt dafür,
dass

- ein Client im Manifest nur seine eigenen Archive sieht,
- er nur neue Archive anlegen kann (Löschen, Umbenennen, Ersetzen: abgelehnt),
- jedes neue Archiv nach dem festen Schema benannt wird (Client + Zeitpunkt),
- hochgeladene Daten zu ihrer ID passen (SHA-256) und vorhandene Objekte nie
  überschrieben werden, sodass kein Client fremde Backups verfälschen kann,
- gefährliche Aufrufe (list/scan/check/destroy/break_lock/Schlüssel) gesperrt sind.

Abgebrochene Backups bleiben als ``….checkpoint`` erhalten; der nächste Lauf
setzt darauf auf (Deduplizierung).
"""

import argparse
import datetime as dt
import hashlib
import json
import logging
import os
import re
import sys
import time

from borg.crypto.key import PlaintextKey
from borg.helpers import StableDict, msgpack
from borg.helpers.errors import Error, IntegrityError
from borg.helpers.manifest import Manifest
from borg.helpers.process import SigHup, SigTerm, raising_signal_handler, signal_handler
from borg.item import ArchiveItem, ManifestItem
from borg.logger import setup_logging
from borg.remote import RepositoryServer
from borg.repository import Repository

from . import naming

CONFIG = os.environ.get("BORGSRV_SERVE_CONFIG", "/etc/borgsrv/serve.json")
MANIFEST_ID = Manifest.MANIFEST_ID
ISO = "%Y-%m-%dT%H:%M:%S.%f"
CHECKPOINT_SUFFIX = re.compile(naming.CHECKPOINT_RE + r"\Z")
PLAINTEXT = PlaintextKey.TYPE

log = logging.getLogger("borgsrv.serve")


class Denied(Error):
    """Borg Server: {}"""


def _s(v):
    return v.decode() if isinstance(v, bytes) else v


class SessionStatus:
    """Zustand der Verbindung für die App: /run/borgsrv/sessions/<client>.<pid>.json."""

    def __init__(self, directory, client):
        self.path = os.path.join(directory, f"{client}.{os.getpid()}.json") if directory else None
        self.data = {"client": client, "pid": os.getpid(), "state": "verbunden", "bytes": 0,
                     "since": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
        self.written = 0.0

    def _write(self):
        if not self.path:
            return
        self.data["updated"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f)
            os.replace(tmp, self.path)
            self.written = time.monotonic()
        except OSError:
            self.path = None    # ohne Statusdatei weitermachen

    def set(self, state):
        self.data["state"] = state
        self._write()

    def add(self, n):
        self.data["bytes"] += n
        if self.data["state"] != "sichert":
            self.data["state"] = "sichert"
            self._write()
        elif time.monotonic() - self.written > 10:
            self._write()

    def remove(self):
        if self.path:
            for p in (self.path, self.path + ".tmp"):
                try:
                    os.unlink(p)
                except OSError:
                    pass


class GuardedServer(RepositoryServer):
    def __init__(self, client, cfg):
        super().__init__(restrict_to_paths=(), restrict_to_repositories=(), append_only=True, storage_quota=None)
        self.client = client
        self.repo_path = cfg["repo"]
        self.template = cfg.get("template") or naming.DEFAULT_TEMPLATE
        self.clients = sorted(set(cfg.get("clients") or []) | {client})
        self.lock_wait = int(cfg.get("lock_wait") or 12 * 3600)
        self.key = PlaintextKey(None)
        self.orphans = set()    # Original-Archivobjekte umbenannter Archive (committet), am Ende löschen
        self.status = SessionStatus(cfg.get("sessions"), client)
        self._reset_session()

    def _reset_session(self):
        self.baseline = {}      # Archive, wie der Client sie kennt: Name -> ID
        self.new_ids = set()    # in dieser Sitzung neu geschriebene Objekte
        self.name_map = {}      # Client-Name -> Name im Repo (in dieser Sitzung angelegt)
        self.id_map = {}        # Client-ID -> ID im Repo (umbenannte Archive)
        self.pending_orphans = set()
        self.dirty = False

    # Verbindung --------------------------------------------------------------
    def open(self, path, create=False, lock_wait=None, lock=True, exclusive=None, append_only=False,
             make_parent_dirs=False):
        if create:
            raise Denied("Das Repo legt die App an, borg init ist nicht nötig.")
        self.status.set("wartet")
        # Pfad des Clients spielt keine Rolle; immer exklusiv sperren (ein Schreiber).
        self.repository = Repository(self.repo_path, create=False, lock_wait=max(lock_wait or 0, self.lock_wait),
                                     lock=True, append_only=True, storage_quota=None, exclusive=True)
        self.repository.__enter__()
        close = self.repository.close

        def close_with_cleanup():
            try:
                self._drop_orphans()
            finally:
                close()
        self.repository.close = close_with_cleanup
        cdata = self.repository.get(MANIFEST_ID)
        if cdata[0] != PLAINTEXT:
            raise Denied("Das Repo ist verschlüsselt; der Wächter kann es nicht prüfen.")
        self._reset_session()
        self.status.set("verbunden")
        log.debug("Client %s: Repo %s geöffnet", self.client, self.repo_path)
        return self.repository.id

    # Manifest ----------------------------------------------------------------
    def _real_manifest(self):
        data = self.key.decrypt(None, self.repository.get(MANIFEST_ID))
        d, _ = self.key.unpack_and_verify_manifest(data)
        return ManifestItem(internal_dict=d)

    def _own(self, name):
        return naming.owner(self.template, name, self.clients) == self.client

    def _pack_manifest(self, archives, timestamp, config, item_keys, deterministic=False):
        m = ManifestItem(version=1, archives=StableDict(archives), timestamp=timestamp, config=StableDict(config),
                         item_keys=tuple(sorted({_s(k) for k in item_keys})))
        d = m.as_dict()
        salt = hashlib.sha512(msgpack.packb(d)).digest() if deterministic else None
        return self.key.encrypt(self.key.pack_and_authenticate_metadata(d, salt=salt))

    def get(self, id):
        if id != MANIFEST_ID:
            return self.repository.get(id)
        real = self._real_manifest()
        own = {k: v for k, v in real.archives.items() if self._own(_s(k))}
        self.baseline = {_s(k): v[b"id"] for k, v in own.items()}
        return self._pack_manifest(own, real.timestamp, real.config, real.get("item_keys", ()), deterministic=True)

    def _put_manifest(self, cdata):
        if cdata[0] != PLAINTEXT:
            raise Denied("Nur unverschlüsselte Daten.")
        d, _ = self.key.unpack_and_verify_manifest(self.key.decrypt(None, cdata))
        cm = ManifestItem(internal_dict=d)
        wanted = {_s(k): v for k, v in cm.archives.items()}
        removed = [n for n, i in self.baseline.items() if n not in wanted or wanted[n][b"id"] != i]
        added = {n: v for n, v in wanted.items() if self.baseline.get(n) != v[b"id"]}

        real = self._real_manifest()
        archives = dict(real.archives)
        self.dirty = True
        for n in removed:
            if n not in self.name_map:
                raise Denied(f"Archive löschen, umbenennen oder ersetzen ist nicht erlaubt ({n}).")
            archives.pop(self.name_map.pop(n).encode(), None)   # eigener Checkpoint dieser Sitzung
        for n, v in added.items():
            if v[b"id"] not in self.new_ids:
                raise Denied(f"Nur neu geschriebene Archive dürfen hinzukommen ({n}).")
            name, aid, ts = self._adopt(n, v[b"id"], archives)
            archives[name.encode()] = {b"id": aid, b"time": ts.encode()}
            self.name_map[n] = name
            log.info("Client %s: Archiv %s -> %s", self.client, n, name)

        stamp = cm.timestamp
        nxt = (dt.datetime.strptime(real.timestamp, ISO) + dt.timedelta(microseconds=1)).strftime(ISO)
        stamp = max(stamp, nxt)
        keys = set(real.get("item_keys", ())) | set(cm.get("item_keys", ()))
        self.repository.put(MANIFEST_ID, self._pack_manifest(archives, stamp, real.config, keys))
        self.baseline = {n: v[b"id"] for n, v in wanted.items()}

    def _adopt(self, client_name, cid, archives):
        """Neues Archiv übernehmen: Name nach Schema, Archiv-Objekt ggf. neu schreiben."""
        plain = self.key.decrypt(cid, self.repository.get(cid))
        meta, _, _ = self.key.unpack_and_verify_archive(plain)
        item = ArchiveItem(internal_dict=meta)
        start = dt.datetime.strptime(_s(item.time), ISO).replace(tzinfo=dt.timezone.utc)
        end = dt.datetime.strptime(_s(item.get("time_end") or item.time), ISO).replace(tzinfo=dt.timezone.utc)
        cp = CHECKPOINT_SUFFIX.search(client_name)
        names = [_s(k) for k in archives]
        counter = naming.next_counter(self.template, self.client, names, self.clients) \
            if naming.uses_counter(self.template) else None
        name = naming.unique_name(self.template, self.client, start, set(names), end=end, counter=counter,
                                  suffix=cp.group(0) if cp else "")
        if _s(item.name) == name:
            return name, cid, _s(item.time)
        item.name = name
        new_plain = self.key.pack_and_authenticate_metadata(item.as_dict(), context=b"archive")
        nid = self.key.id_hash(new_plain)
        self.repository.put(nid, self.key.encrypt(new_plain))
        self.new_ids.add(nid)
        # Das Original bleibt bis zum Ende der Sitzung, der Client liest es evtl. noch (--stats).
        self.id_map[cid] = nid
        self.pending_orphans.add(cid)
        return name, nid, _s(item.time)

    def _drop_orphans(self):
        """Am Sitzungsende: Original-Objekte umbenannter Archive löschen (eigene Transaktion)."""
        if not self.orphans or self.repository is None:
            return
        if self.dirty:
            self.repository.rollback()      # Halbfertiges des Clients nie mitcommitten
        for cid in self.orphans:
            if cid in self.repository:
                self.repository.delete(cid)
        self.repository.commit(compact=False)
        self.orphans.clear()

    # Objekte -----------------------------------------------------------------
    def put(self, id, data, wait=True):
        if id == MANIFEST_ID:
            return self._put_manifest(data)
        if not data or data[0] != PLAINTEXT:
            raise Denied("Nur unverschlüsselte Daten (das Repo ist mit --encryption=none angelegt).")
        try:
            self.key.decrypt(id, data)      # entpacken und SHA-256 gegen die ID prüfen
        except IntegrityError as e:
            raise Denied("Daten passen nicht zu ihrer ID.") from e
        if id in self.repository:
            return None                     # vorhandene Objekte nie überschreiben
        self.repository.put(id, data, wait=wait)
        self.new_ids.add(id)
        self.dirty = True
        self.status.add(len(data))
        return None

    def delete(self, id, wait=True):
        """Nur selbst in dieser Sitzung Geschriebenes löschen (überholte Checkpoints), sonst still ignorieren."""
        if id in self.id_map:               # umbenanntes Archiv: neue Fassung und Original
            targets = (self.id_map.pop(id), id)
            self.pending_orphans.discard(id)   # committete Originale bleiben vorgemerkt (Rollback möglich)
        elif id in self.new_ids:
            targets = (id,)
        else:
            return None
        for t in targets:
            if t in self.repository:
                self.repository.delete(t, wait=wait)
                self.new_ids.discard(t)
                self.dirty = True
        return None

    def rollback(self):
        self.repository.rollback()
        orphans = self.orphans
        self._reset_session()
        self.orphans = orphans

    def commit(self, save_space=False, compact=True, threshold=0.1, cleanup_commits=False):
        res = self.repository.commit(compact=False)
        self.orphans |= self.pending_orphans
        self.pending_orphans = set()
        self.dirty = False
        return res

    def __len__(self):
        return len(self.repository)

    # Gesperrt ----------------------------------------------------------------
    def _deny(self, what):
        raise Denied(f"{what} ist für Clients gesperrt; das übernimmt die App.")

    def list(self, limit=None, marker=None):
        self._deny("Auflisten aller Objekte")

    def scan(self, limit=None, marker=None):
        self._deny("Auflisten aller Objekte")

    def check(self, repair=False, save_space=False, max_duration=0):
        self._deny("borg check")

    def destroy(self):
        self._deny("Repo löschen")

    def break_lock(self):
        self._deny("Sperre brechen")

    def save_key(self, keydata):
        self._deny("Schlüssel ändern")

    def get_free_nonce(self):
        self._deny("Verschlüsselung")

    def commit_nonce_reservation(self, next_unreserved, start_nonce):
        self._deny("Verschlüsselung")

    def inject_exception(self, kind):
        self._deny("Testaufruf")


def main():
    ap = argparse.ArgumentParser(prog="borgsrv-serve")
    ap.add_argument("--client", required=True)
    ap.add_argument("--config", default=CONFIG)
    args = ap.parse_args()
    with open(args.config, encoding="utf-8") as f:
        cfg = json.load(f)
    os.environ["TZ"] = cfg.get("tz") or "UTC"
    time.tzset()
    os.umask(0o077)
    setup_logging(is_serve=True, level="info")
    server = GuardedServer(args.client, cfg)
    with signal_handler("SIGINT", raising_signal_handler(KeyboardInterrupt)), \
            signal_handler("SIGHUP", raising_signal_handler(SigHup)), \
            signal_handler("SIGTERM", raising_signal_handler(SigTerm)):
        try:
            server.serve()
        except (KeyboardInterrupt, SigHup, SigTerm):
            pass
        finally:
            try:
                if server.repository is not None:
                    server.repository.close()
            except Exception:  # noqa: BLE001 - schon geschlossen
                pass
            server.status.remove()
    return 0


if __name__ == "__main__":
    sys.exit(main())
