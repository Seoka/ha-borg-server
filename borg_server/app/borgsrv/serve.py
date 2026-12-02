# SPDX-License-Identifier: GPL-3.0-or-later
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

Puffer (ab 0.5.0): Der Client hält das Repo nicht mehr gesperrt. Er liest es
ohne Sperre und schreibt neue Objekte in eine eigene Einheit im Puffer
(``buffer.py``); ``commit`` schreibt den Stand dort fest. Die App überträgt ihn
ins Repo, sobald es frei ist. So können mehrere Clients und Home Assistant
gleichzeitig sichern. Ist der Puffer voll, wartet der Client, bis er das Repo
für sich hat, überträgt zuerst seinen Puffer und schreibt den Rest direkt.

Abgebrochene Backups bleiben als ``….checkpoint`` erhalten; der nächste Lauf
setzt darauf auf (Deduplizierung).
"""

import argparse
import datetime as dt
import fcntl
import json
import logging
import os
import re
import sys
import time

from borg.crypto.file_integrity import FileIntegrityError, IntegrityCheckedFile
from borg.crypto.key import PlaintextKey
from borg.hashindex import NSIndex
from borg.helpers.errors import Error, IntegrityError
from borg.helpers.manifest import Manifest
from borg.helpers.process import SigHup, SigTerm, raising_signal_handler, signal_handler
from borg.item import ArchiveItem, ManifestItem
from borg.logger import setup_logging
from borg.remote import RepositoryServer
from borg.repository import Repository

from . import buffer, merge, naming

CONFIG = os.environ.get("BORGSRV_SERVE_CONFIG", "/etc/borgsrv/serve.json")
MANIFEST_ID = Manifest.MANIFEST_ID
ISO = merge.ISO
CHECKPOINT_SUFFIX = re.compile(naming.CHECKPOINT_RE + r"\Z")
PLAINTEXT = PlaintextKey.TYPE

log = logging.getLogger("borgsrv.serve")


class Denied(Error):
    """Borg Server: {}"""


class _Retry(Exception):
    pass


def _s(v):
    return v.decode() if isinstance(v, bytes) else v


class ReadView(Repository):
    """Repo ohne Sperre lesen: nie reparieren oder schreiben, bei laufendem Commit neu versuchen."""

    def check_transaction(self):
        if self.io.get_segments_transaction_id() != self.get_index_transaction_id():
            raise _Retry()

    def open_index(self, transaction_id, auto_recover=True):
        if transaction_id is None:
            return NSIndex()
        path = os.path.join(self.path, "index.%d" % transaction_id)
        try:
            integrity = self._read_integrity(transaction_id, b"index")
            with IntegrityCheckedFile(path, write=False, integrity_data=integrity) as fd:
                return NSIndex.read(fd)
        except (ValueError, OSError, FileIntegrityError) as e:
            raise _Retry() from e

    def load(self):
        """Index einmal laden (und dabei warten, falls gerade jemand committet)."""
        for _ in range(600):
            try:
                self.index = self.open_index(self.get_transaction_id())
                return
            except _Retry:
                self.index = None
                time.sleep(1)
        raise Denied("Repo-Index nicht lesbar (wird gerade geschrieben?).")

    def put(self, *a, **kw):
        raise AssertionError("Lesesicht ist schreibgeschützt.")

    def delete(self, *a, **kw):
        raise AssertionError("Lesesicht ist schreibgeschützt.")


class SessionStatus:
    """Zustand der Verbindung für die App: /run/borgsrv/sessions/<client>.<pid>.json."""

    def __init__(self, directory, client):
        self.path = os.path.join(directory, f"{client}.{os.getpid()}.json") if directory else None
        self.data = {"client": client, "pid": os.getpid(), "state": "wartet", "reason": "client", "bytes": 0,
                     "mode": None, "since": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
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

    def set(self, state, reason=None, **extra):
        self.data["state"] = state
        self.data["reason"] = reason
        self.data.update(extra)
        self._write()

    def add(self, n):
        self.data["bytes"] += n
        if self.data["state"] != "sichert":
            self.data["state"], self.data["reason"] = "sichert", None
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


class _Locks:
    """Sperren über Prozesse: eine Sitzung je Client, compact nur ohne Sitzungen."""

    def __init__(self):
        self.fds = []

    def take(self, path, mode, on_wait=None):
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o660)
        waited = False
        while True:
            try:
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not waited and on_wait:
                    on_wait()
                waited = True
                time.sleep(1)
        self.fds.append(fd)

    def release(self):
        for fd in reversed(self.fds):
            os.close(fd)
        self.fds = []


class GuardedServer(RepositoryServer):
    def __init__(self, client, cfg):
        super().__init__(restrict_to_paths=(), restrict_to_repositories=(), append_only=True, storage_quota=None)
        self.client = client
        self.cfg = cfg
        self.repo_path = cfg["repo"]
        self.template = cfg.get("template") or naming.DEFAULT_TEMPLATE
        self.clients = sorted(set(cfg.get("clients") or []) | {client})
        self.lock_wait = int(cfg.get("lock_wait") or 12 * 3600)
        self.key = PlaintextKey(None)
        self.buf = buffer.Buffer.from_config(cfg) if cfg.get("buffer") else None
        self.mode = None            # "puffer" oder "direkt"
        self.unit = None            # eigene Einheit im Puffer
        self.earlier = []           # frühere, noch nicht übertragene Einheiten dieses Clients
        self.view = None            # Lesesicht auf das Repo (Puffermodus)
        self.locks = _Locks()
        self.orphans = set()        # Original-Archivobjekte umbenannter Archive (committet), am Ende löschen
        self.status = SessionStatus(cfg.get("sessions"), client)
        self.adds = {}              # Puffermodus: neue Archive dieser Sitzung (Repo-Name -> {id, time})
        self.adds_committed = {}
        self.stamp = ""             # Puffermodus: Zeitstempel des zuletzt vom Client geschriebenen Manifests
        self.item_keys = set()
        self._reset_session()

    def _reset_session(self):
        self.baseline = {}      # Archive, wie der Client sie kennt: Name -> ID
        self.new_ids = set()    # in dieser Sitzung neu geschriebene Objekte
        self.name_map = {}      # Client-Name -> Name im Repo (in dieser Sitzung angelegt)
        self.id_map = {}        # Client-ID -> ID im Repo (umbenannte Archive)
        self.pending_orphans = set()
        self.dirty = False
        self.adds = dict(self.adds_committed)

    # Verbindung --------------------------------------------------------------
    def open(self, path, create=False, lock_wait=None, lock=True, exclusive=None, append_only=False,
             make_parent_dirs=False):
        if create:
            raise Denied("Das Repo legt die App an, borg init ist nicht nötig.")
        self.lock_wait = max(lock_wait or 0, self.lock_wait)
        if self.buf and self.buf.ready():
            self._open_buffered()
        else:
            self._open_direct()
        self.status.set("verbunden", mode=self.mode)
        log.debug("Client %s: Repo %s geöffnet (%s)", self.client, self.repo_path, self.mode)
        return self.repository.id

    def _wrap_close(self, repository):
        close = repository.close

        def close_with_cleanup():
            try:
                self._finish()
            finally:
                close()
                self.locks.release()
        repository.close = close_with_cleanup

    def _open_direct(self):
        self.status.set("wartet", "repo")
        self.repository = Repository(self.repo_path, create=False, lock_wait=self.lock_wait, lock=True,
                                     append_only=True, storage_quota=None, exclusive=True)
        self.repository.__enter__()
        self._wrap_close(self.repository)
        self.mode = "direkt"
        self._check_plaintext()
        self._reset_session()

    def _open_buffered(self):
        wait = lambda reason: (lambda: self.status.set("wartet", reason))  # noqa: E731
        # Eine Sitzung je Client; compact (löscht Segmente) nur, wenn niemand ohne Sperre liest.
        self.locks.take(self.buf.client_lock(self.client), fcntl.LOCK_EX, wait("client"))
        self.locks.take(self.buf.gate_path, fcntl.LOCK_SH, wait("repo"))
        self.view = ReadView(self.repo_path, create=False, lock=False, append_only=True)
        self.view.__enter__()
        self.view.load()
        self.repository = self.view
        self._wrap_close(self.view)
        self.mode = "puffer"
        self._check_plaintext()
        self.earlier = [buffer.ObjectUnit(self.buf, m["uid"]) for m in buffer.committed_units(self.buf, self.client)]
        for u in self.earlier:
            self.item_keys |= set(u.data.get("item_keys", []))
        uid = f"{self.client}-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        self.unit = buffer.ObjectUnit(self.buf, uid, client=self.client, create=True)
        self.adds_committed = {}
        self._reset_session()

    def _check_plaintext(self):
        cdata = self._raw_get(MANIFEST_ID)
        if cdata[0] != PLAINTEXT:
            raise Denied("Das Repo ist verschlüsselt; der Wächter kann es nicht prüfen.")

    # Objektzugriff je Modus -----------------------------------------------------
    def _in_buffer(self, id):
        if self.unit is not None and id in self.unit:
            return True
        return any(id in u for u in self.earlier)

    def _has(self, id):
        return self._in_buffer(id) or id in self.repository

    def _raw_get(self, id):
        if self.mode == "puffer" and id != MANIFEST_ID:
            for u in [self.unit, *reversed(self.earlier)]:
                if u is not None and id in u:
                    return u.get(id)
        return self.repository.get(id)

    def _store(self, id, data):
        if self.mode == "puffer":
            try:
                self.unit.put(id, data)
                return
            except buffer.BufferFull:
                self._go_direct()
        self.repository.put(id, data)

    def _remove(self, id):
        if self.mode == "puffer":
            self.unit.delete(id)
        elif id in self.repository:
            self.repository.delete(id)

    # Puffer voll: erst übertragen, dann direkt weiter ---------------------------
    def _go_direct(self):
        log.info("Client %s: Puffer voll, warte auf das Repo und übertrage zuerst den Puffer.", self.client)
        self.status.set("wartet", "puffer")
        real = Repository(self.repo_path, create=False, lock_wait=self.lock_wait, lock=True,
                          append_only=True, storage_quota=None, exclusive=True)
        real.__enter__()
        try:
            # 1. Festgeschriebenes (frühere Einheiten und diese bis zum letzten commit) übertragen und committen.
            if self.earlier:
                merge.merge_into(real, self.key, self.buf, [{"uid": u.uid} for u in self.earlier])
            if self.unit.meta.get("commits", 0):
                # Originale umbenannter Archive mitnehmen: der Client liest sie evtl. noch, gelöscht wird am Ende.
                merge.merge_into(real, self.key, self.buf, [{"uid": self.unit.uid}], skip_orphans=False)
            if self.earlier or self.unit.meta.get("commits", 0):
                real.commit(compact=False)
            # 2. Noch nicht Festgeschriebenes dieser Sitzung in die offene Transaktion des Repos.
            for id in list(self.unit.pending):
                if id not in real:
                    real.put(id, self.unit.get(id))
            for id in self.unit.dropped:
                if id in real and id in self.new_ids:
                    real.delete(id)
        except BaseException:
            real.close()
            raise
        for u in self.earlier:
            self.buf.remove_unit(u.uid)
        self.buf.remove_unit(self.unit.uid)
        self.earlier, self.unit = [], None
        if self.adds != self.adds_committed:
            m = merge.read_manifest(real, self.key)
            archives = dict(m.archives)
            for n in set(self.adds_committed) - set(self.adds):
                archives.pop(n.encode(), None)
            for n, a in self.adds.items():
                archives[n.encode()] = {b"id": bytes.fromhex(a["id"]), b"time": a["time"].encode()}
            real.put(MANIFEST_ID, merge.pack_manifest(self.key, archives, merge.later_stamp(m.timestamp, self.stamp),
                                                     m.config, set(m.get("item_keys", ())) | self.item_keys))
        old = self.view
        self.repository = real
        self._wrap_close(real)
        self.view = None
        self.mode = "direkt"
        self.dirty = True
        try:
            old.close()
        except Exception:  # noqa: BLE001
            pass
        self.status.set("sichert", mode=self.mode)
        log.info("Client %s: Puffer übertragen, schreibe direkt ins Repo weiter.", self.client)

    # Manifest ----------------------------------------------------------------
    def _real_manifest(self):
        return merge.read_manifest(self.repository, self.key)

    def _visible_archives(self, real):
        """Archive des Repos plus noch gepufferte (frühere Einheiten und diese Sitzung)."""
        archives = dict(real.archives)
        if self.mode == "puffer":
            for u in self.earlier:
                for n, a in u.data.get("adds", {}).items():
                    archives[n.encode()] = {b"id": bytes.fromhex(a["id"]), b"time": a["time"].encode()}
            for n, a in self.adds.items():
                archives[n.encode()] = {b"id": bytes.fromhex(a["id"]), b"time": a["time"].encode()}
        return archives

    def _own(self, name):
        return naming.owner(self.template, name, self.clients) == self.client

    def get(self, id):
        if id != MANIFEST_ID:
            return self._raw_get(id)
        real = self._real_manifest()
        own = {k: v for k, v in self._visible_archives(real).items() if self._own(_s(k))}
        self.baseline = {_s(k): v[b"id"] for k, v in own.items()}
        keys = set(real.get("item_keys", ())) | self.item_keys
        stamp = max([real.timestamp, self.stamp] + [u.data.get("timestamp", "") for u in self.earlier])
        return merge.pack_manifest(self.key, own, stamp, real.config, keys, deterministic=True)

    def _put_manifest(self, cdata):
        if cdata[0] != PLAINTEXT:
            raise Denied("Nur unverschlüsselte Daten.")
        d, _ = self.key.unpack_and_verify_manifest(self.key.decrypt(None, cdata))
        cm = ManifestItem(internal_dict=d)
        wanted = {_s(k): v for k, v in cm.archives.items()}
        removed = [n for n, i in self.baseline.items() if n not in wanted or wanted[n][b"id"] != i]
        added = {n: v for n, v in wanted.items() if self.baseline.get(n) != v[b"id"]}

        real = self._real_manifest()
        archives = self._visible_archives(real)
        self.dirty = True
        for n in removed:
            if n not in self.name_map:
                raise Denied(f"Archive löschen, umbenennen oder ersetzen ist nicht erlaubt ({n}).")
            gone = self.name_map.pop(n)          # eigener Checkpoint dieser Sitzung
            archives.pop(gone.encode(), None)
            self.adds.pop(gone, None)
        for n, v in added.items():
            if v[b"id"] not in self.new_ids:
                raise Denied(f"Nur neu geschriebene Archive dürfen hinzukommen ({n}).")
            name, aid, ts = self._adopt(n, v[b"id"], archives)
            archives[name.encode()] = {b"id": aid, b"time": ts.encode()}
            self.adds[name] = {"id": aid.hex(), "time": ts}
            self.name_map[n] = name
            log.info("Client %s: Archiv %s -> %s", self.client, n, name)
        self.item_keys |= {_s(k) for k in cm.get("item_keys", ())}
        self.stamp = max(self.stamp, _s(cm.timestamp))
        if self.mode == "direkt":
            stamp = merge.later_stamp(real.timestamp, cm.timestamp)
            keys = set(real.get("item_keys", ())) | self.item_keys
            self.repository.put(MANIFEST_ID, merge.pack_manifest(self.key, dict(
                (k, v) for k, v in archives.items()), stamp, real.config, keys))
        self.baseline = {n: v[b"id"] for n, v in wanted.items()}

    def _adopt(self, client_name, cid, archives):
        """Neues Archiv übernehmen: Name nach Schema, Archiv-Objekt ggf. neu schreiben."""
        plain = self.key.decrypt(cid, self._raw_get(cid))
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
        self._store(nid, self.key.encrypt(new_plain))
        self.new_ids.add(nid)
        # Das Original bleibt bis zum Ende der Sitzung, der Client liest es evtl. noch (--stats).
        self.id_map[cid] = nid
        self.pending_orphans.add(cid)
        return name, nid, _s(item.time)

    def _finish(self):
        """Sitzungsende: Halbfertiges verwerfen, Originale umbenannter Archive löschen."""
        if self.mode == "puffer" and self.unit is not None:
            self.unit.rollback()
            if self.orphans and self.unit.meta.get("commits", 0):
                for cid in self.orphans:
                    self.unit.delete(cid)
                self.unit.commit(adds=self.adds_committed, item_keys=self.item_keys, timestamp=self.stamp)
            kept = self.unit.close()
            log.info("Client %s: Sitzung beendet, %s.", self.client,
                     "Stand im Puffer, Übertragung folgt" if kept else "nichts festgeschrieben")
            self.orphans.clear()
            return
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
        if self._has(id):
            return None                     # vorhandene Objekte nie überschreiben
        self._store(id, data)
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
            self._remove(t)
            self.new_ids.discard(t)
            self.dirty = True
        return None

    def rollback(self):
        if self.mode == "puffer":
            self.unit.rollback()
        else:
            self.repository.rollback()
        orphans = self.orphans
        self._reset_session()
        self.orphans = orphans

    def commit(self, save_space=False, compact=True, threshold=0.1, cleanup_commits=False):
        if self.mode == "puffer":
            self.unit.commit(adds=self.adds, item_keys=self.item_keys, timestamp=self.stamp,
                             orphans=self.orphans | self.pending_orphans)
            self.adds_committed = dict(self.adds)
            res = None
        else:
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
    os.umask(0o027)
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
            server.locks.release()
            server.status.remove()
    return 0


if __name__ == "__main__":
    sys.exit(main())
