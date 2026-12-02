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
PLAINTEXT = PlaintextKey.TYPE

log = logging.getLogger("borgsrv.serve")


def _archive_entry(entry):
    return {b"id": bytes.fromhex(entry["id"]), b"time": entry["time"].encode()}


def _close_quietly(repository):
    try:
        repository.close()
    except Exception:
        pass


class Denied(Error):
    """Borg Server: {}"""


class _CommitInProgress(Exception):
    pass


def _s(v):
    return v.decode() if isinstance(v, bytes) else v


class ReadView(Repository):
    """Repo ohne Sperre lesen: nie reparieren oder schreiben, bei laufendem Commit neu versuchen."""

    def check_transaction(self):
        """Statt den Index zu reparieren: neu versuchen, wenn gerade jemand committet."""
        if self.io.get_segments_transaction_id() != self.get_index_transaction_id():
            raise _CommitInProgress()

    def open_index(self, transaction_id, auto_recover=True):
        """Index nur lesen; ist er unvollständig oder beschädigt, neu versuchen statt neu aufzubauen."""
        if transaction_id is None:
            return NSIndex()
        path = os.path.join(self.path, "index.%d" % transaction_id)
        try:
            integrity = self._read_integrity(transaction_id, b"index")
            with IntegrityCheckedFile(path, write=False, integrity_data=integrity) as fd:
                return NSIndex.read(fd)
        except (ValueError, OSError, FileIntegrityError) as e:
            raise _CommitInProgress() from e

    def load(self):
        """Index einmal laden (und dabei warten, falls gerade jemand committet)."""
        for _ in range(600):
            try:
                self.index = self.open_index(self.get_transaction_id())
                return
            except _CommitInProgress:
                self.index = None
                time.sleep(1)
        raise Denied("Repo-Index nicht lesbar (wird gerade geschrieben?).")

    def put(self, *a, **kw):
        """Gesperrt: die Lesesicht schreibt nie."""
        raise AssertionError("Lesesicht ist schreibgeschützt.")

    def delete(self, *a, **kw):
        """Gesperrt: die Lesesicht schreibt nie."""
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
            self._continue_without_status_file()

    def _continue_without_status_file(self):
        self.path = None

    def set(self, state, reason=None, **extra):
        """Zustand setzen (mit Grund und weiteren Feldern) und sofort schreiben."""
        self.data["state"] = state
        self.data["reason"] = reason
        self.data.update(extra)
        self._write()

    def add(self, n):
        """Hochgeladene Bytes zählen; schreibt beim Wechsel auf „sichert“ und danach höchstens alle 10 s."""
        self.data["bytes"] += n
        if self.data["state"] != "sichert":
            self.data["state"], self.data["reason"] = "sichert", None
            self._write()
        elif time.monotonic() - self.written > 10:
            self._write()

    def remove(self):
        """Statusdatei löschen (Sitzungsende)."""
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
        buffer.wait_for_flock(fd, mode, on_wait=on_wait)
        self.fds.append(fd)

    def release(self):
        for fd in reversed(self.fds):
            os.close(fd)
        self.fds = []


class GuardedServer(RepositoryServer):
    """``borg serve`` für einen Client: sieht nur eigene Archive, legt nur neue an, schreibt in den Puffer."""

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
        self.mode = None
        self.own_unit = None
        self.earlier_units = []
        self.read_view = None
        self.locks = _Locks()
        self.renamed_originals = set()
        self.status = SessionStatus(cfg.get("sessions"), client)
        self.new_archives = {}
        self.new_archives_committed = {}
        self.client_manifest_stamp = ""
        self.item_keys = set()
        self._reset_session()

    def _reset_session(self):
        self.archives_known_to_client = {}
        self.written_ids = set()
        self.repo_name_for_client_name = {}
        self.repo_id_for_client_id = {}
        self.renamed_originals_uncommitted = set()
        self.dirty = False
        self.new_archives = dict(self.new_archives_committed)

    def open(self, path, create=False, lock_wait=None, lock=True, exclusive=None, append_only=False,
             make_parent_dirs=False):
        """Repo öffnen: im Puffermodus ohne Sperre über die ReadView, sonst exklusiv gesperrt."""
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
                self._end_session()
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

    def _report_waiting_for(self, reason):
        return lambda: self.status.set("wartet", reason)

    def _open_buffered(self):
        self.locks.take(self.buf.client_lock(self.client), fcntl.LOCK_EX, self._report_waiting_for("client"))
        self.locks.take(self.buf.gate_path, fcntl.LOCK_SH, self._report_waiting_for("repo"))
        self.read_view = ReadView(self.repo_path, create=False, lock=False, append_only=True)
        self.read_view.__enter__()
        self.read_view.load()
        self.repository = self.read_view
        self._wrap_close(self.read_view)
        self.mode = "puffer"
        self._check_plaintext()
        self.earlier_units = [buffer.ObjectUnit(self.buf, m["uid"]) for m in buffer.committed_units(self.buf, self.client)]
        for u in self.earlier_units:
            self.item_keys |= set(u.data.get("item_keys", []))
        uid = f"{self.client}-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        self.own_unit = buffer.ObjectUnit(self.buf, uid, client=self.client, create=True)
        self.new_archives_committed = {}
        self._reset_session()

    def _check_plaintext(self):
        cdata = self._raw_get(MANIFEST_ID)
        if cdata[0] != PLAINTEXT:
            raise Denied("Das Repo ist verschlüsselt; der Wächter kann es nicht prüfen.")

    def _in_buffer(self, id):
        if self.own_unit is not None and id in self.own_unit:
            return True
        return any(id in u for u in self.earlier_units)

    def _has(self, id):
        return self._in_buffer(id) or id in self.repository

    def _raw_get(self, id):
        if self.mode == "puffer" and id != MANIFEST_ID:
            for u in [self.own_unit, *reversed(self.earlier_units)]:
                if u is not None and id in u:
                    return u.get(id)
        return self.repository.get(id)

    def _store(self, id, data):
        if self.mode == "puffer":
            try:
                self.own_unit.put(id, data)
                return
            except buffer.BufferFull:
                self._go_direct()
        self.repository.put(id, data)

    def _remove(self, id):
        if self.mode == "puffer":
            self.own_unit.delete(id)
        elif id in self.repository:
            self.repository.delete(id)

    def _go_direct(self):
        log.info("Client %s: Puffer voll, warte auf das Repo und übertrage zuerst den Puffer.", self.client)
        self.status.set("wartet", "puffer")
        real = Repository(self.repo_path, create=False, lock_wait=self.lock_wait, lock=True,
                          append_only=True, storage_quota=None, exclusive=True)
        real.__enter__()
        try:
            self._commit_buffered_state_into(real)
            self._copy_uncommitted_into(real)
        except BaseException:
            real.close()
            raise
        self._drop_transferred_units()
        if self.new_archives != self.new_archives_committed:
            self._write_uncommitted_manifest(real)
        self._switch_to_direct(real)
        self.status.set("sichert", mode=self.mode)
        log.info("Client %s: Puffer übertragen, schreibe direkt ins Repo weiter.", self.client)

    def _commit_buffered_state_into(self, real):
        own_unit_committed = self.own_unit.meta.get("commits", 0)
        if self.earlier_units:
            merge.merge_into(real, self.key, self.buf, [{"uid": u.uid} for u in self.earlier_units])
        if own_unit_committed:
            merge.merge_into(real, self.key, self.buf, [{"uid": self.own_unit.uid}],
                             keep_renamed_originals=True)
        if self.earlier_units or own_unit_committed:
            real.commit(compact=False)

    def _copy_uncommitted_into(self, real):
        for id in list(self.own_unit.uncommitted):
            if id not in real:
                real.put(id, self.own_unit.get(id))
        for id in self.own_unit.deleted_since_commit:
            if id in real and id in self.written_ids:
                real.delete(id)

    def _drop_transferred_units(self):
        for u in self.earlier_units:
            self.buf.remove_unit(u.uid)
        self.buf.remove_unit(self.own_unit.uid)
        self.earlier_units, self.own_unit = [], None

    def _write_uncommitted_manifest(self, real):
        manifest = merge.read_manifest(real, self.key)
        archives = dict(manifest.archives)
        for name in set(self.new_archives_committed) - set(self.new_archives):
            archives.pop(name.encode(), None)
        for name, entry in self.new_archives.items():
            archives[name.encode()] = _archive_entry(entry)
        stamp = merge.later_stamp(manifest.timestamp, self.client_manifest_stamp)
        item_keys = set(manifest.get("item_keys", ())) | self.item_keys
        real.put(MANIFEST_ID, merge.pack_manifest(self.key, archives, stamp, manifest.config, item_keys))

    def _switch_to_direct(self, real):
        old_view = self.read_view
        self.repository = real
        self._wrap_close(real)
        self.read_view = None
        self.mode = "direkt"
        self.dirty = True
        _close_quietly(old_view)

    def _real_manifest(self):
        return merge.read_manifest(self.repository, self.key)

    def _repo_and_buffered_archives(self, real):
        archives = dict(real.archives)
        if self.mode == "puffer":
            for u in self.earlier_units:
                for n, a in u.data.get("adds", {}).items():
                    archives[n.encode()] = _archive_entry(a)
            for n, a in self.new_archives.items():
                archives[n.encode()] = _archive_entry(a)
        return archives

    def _own(self, name):
        return naming.owner(self.template, name, self.clients) == self.client

    def get(self, id):
        """Objekt lesen; das Manifest enthält nur die Archive dieses Clients (samt gepufferten)."""
        if id != MANIFEST_ID:
            return self._raw_get(id)
        real = self._real_manifest()
        own = {k: v for k, v in self._repo_and_buffered_archives(real).items() if self._own(_s(k))}
        self.archives_known_to_client = {_s(k): v[b"id"] for k, v in own.items()}
        keys = set(real.get("item_keys", ())) | self.item_keys
        stamp = max([real.timestamp, self.client_manifest_stamp] + [u.data.get("timestamp", "") for u in self.earlier_units])
        return merge.pack_manifest(self.key, own, stamp, real.config, keys, deterministic=True)

    def _put_manifest(self, cdata):
        if cdata[0] != PLAINTEXT:
            raise Denied("Nur unverschlüsselte Daten.")
        d, _ = self.key.unpack_and_verify_manifest(self.key.decrypt(None, cdata))
        client_manifest = ManifestItem(internal_dict=d)
        wanted = {_s(k): v for k, v in client_manifest.archives.items()}
        known = self.archives_known_to_client
        removed = [n for n, i in known.items() if n not in wanted or wanted[n][b"id"] != i]
        added = {n: v for n, v in wanted.items() if known.get(n) != v[b"id"]}

        real = self._real_manifest()
        archives = self._repo_and_buffered_archives(real)
        self.dirty = True
        for client_name in removed:
            self._drop_own_checkpoint(client_name, archives)
        for client_name, entry in added.items():
            self._add_new_archive(client_name, entry[b"id"], archives)
        self.item_keys |= {_s(k) for k in client_manifest.get("item_keys", ())}
        self.client_manifest_stamp = max(self.client_manifest_stamp, _s(client_manifest.timestamp))
        if self.mode == "direkt":
            stamp = merge.later_stamp(real.timestamp, client_manifest.timestamp)
            keys = set(real.get("item_keys", ())) | self.item_keys
            self.repository.put(MANIFEST_ID, merge.pack_manifest(self.key, dict(archives), stamp, real.config, keys))
        self.archives_known_to_client = {n: v[b"id"] for n, v in wanted.items()}

    def _drop_own_checkpoint(self, client_name, archives):
        if client_name not in self.repo_name_for_client_name:
            raise Denied(f"Archive löschen, umbenennen oder ersetzen ist nicht erlaubt ({client_name}).")
        own_checkpoint = self.repo_name_for_client_name.pop(client_name)
        archives.pop(own_checkpoint.encode(), None)
        self.new_archives.pop(own_checkpoint, None)

    def _add_new_archive(self, client_name, client_id, archives):
        if client_id not in self.written_ids:
            raise Denied(f"Nur neu geschriebene Archive dürfen hinzukommen ({client_name}).")
        name, archive_id, start = self._adopt_with_schema_name(client_name, client_id, archives)
        archives[name.encode()] = {b"id": archive_id, b"time": start.encode()}
        self.new_archives[name] = {"id": archive_id.hex(), "time": start}
        self.repo_name_for_client_name[client_name] = name
        log.info("Client %s: Archiv %s -> %s", self.client, client_name, name)

    def _schema_name(self, client_name, item, archives):
        start = dt.datetime.strptime(_s(item.time), ISO).replace(tzinfo=dt.timezone.utc)
        end = dt.datetime.strptime(_s(item.get("time_end") or item.time), ISO).replace(tzinfo=dt.timezone.utc)
        checkpoint = naming.CHECKPOINT_SUFFIX.search(client_name)
        names = [_s(k) for k in archives]
        counter = naming.counter_for(self.template, self.client, names, self.clients)
        return naming.unique_name(self.template, self.client, start, set(names), end=end, counter=counter,
                                  suffix=checkpoint.group(0) if checkpoint else "")

    def _adopt_with_schema_name(self, client_name, client_id, archives):
        plain = self.key.decrypt(client_id, self._raw_get(client_id))
        meta, _, _ = self.key.unpack_and_verify_archive(plain)
        item = ArchiveItem(internal_dict=meta)
        name = self._schema_name(client_name, item, archives)
        if _s(item.name) == name:
            return name, client_id, _s(item.time)
        item.name = name
        renamed_plain = self.key.pack_and_authenticate_metadata(item.as_dict(), context=b"archive")
        renamed_id = self.key.id_hash(renamed_plain)
        self._store(renamed_id, self.key.encrypt(renamed_plain))
        self.written_ids.add(renamed_id)
        self.repo_id_for_client_id[client_id] = renamed_id
        self.renamed_originals_uncommitted.add(client_id)
        return name, renamed_id, _s(item.time)

    def _end_session(self):
        if self.mode == "puffer" and self.own_unit is not None:
            self._end_buffered_session()
        elif self.renamed_originals and self.repository is not None:
            self._end_direct_session()

    def _end_buffered_session(self):
        self.own_unit.rollback()
        if self.renamed_originals and self.own_unit.meta.get("commits", 0):
            for original in self.renamed_originals:
                self.own_unit.delete(original)
            self.own_unit.commit(adds=self.new_archives_committed, item_keys=self.item_keys,
                                 timestamp=self.client_manifest_stamp)
        kept = self.own_unit.close()
        log.info("Client %s: Sitzung beendet, %s.", self.client,
                 "Stand im Puffer, Übertragung folgt" if kept else "nichts festgeschrieben")
        self.renamed_originals.clear()

    def _end_direct_session(self):
        if self.dirty:
            self.repository.rollback()
        for original in self.renamed_originals:
            if original in self.repository:
                self.repository.delete(original)
        self.repository.commit(compact=False)
        self.renamed_originals.clear()

    def _verify_id_matches_data(self, id, data):
        try:
            self.key.decrypt(id, data)
        except IntegrityError as e:
            raise Denied("Daten passen nicht zu ihrer ID.") from e

    def put(self, id, data, wait=True):
        """Objekt speichern: nur unverschlüsselt, passend zur ID, vorhandene Objekte nie überschreiben."""
        if id == MANIFEST_ID:
            return self._put_manifest(data)
        if not data or data[0] != PLAINTEXT:
            raise Denied("Nur unverschlüsselte Daten (das Repo ist mit --encryption=none angelegt).")
        self._verify_id_matches_data(id, data)
        if self._has(id):
            return None
        self._store(id, data)
        self.written_ids.add(id)
        self.dirty = True
        self.status.add(len(data))
        return None

    def delete(self, id, wait=True):
        """Nur selbst in dieser Sitzung Geschriebenes löschen (überholte Checkpoints), sonst still ignorieren.

        Bei einem umbenannten Archiv fallen neue Fassung und Original weg; schon committete
        Originale bleiben vorgemerkt, damit ein Rollback sie nicht verliert.
        """
        if id in self.repo_id_for_client_id:
            targets = (self.repo_id_for_client_id.pop(id), id)
            self.renamed_originals_uncommitted.discard(id)
        elif id in self.written_ids:
            targets = (id,)
        else:
            return None
        for target in targets:
            self._remove(target)
            self.written_ids.discard(target)
            self.dirty = True
        return None

    def rollback(self):
        """Alles seit dem letzten commit verwerfen; vorgemerkte Originale bleiben."""
        if self.mode == "puffer":
            self.own_unit.rollback()
        else:
            self.repository.rollback()
        renamed_originals = self.renamed_originals
        self._reset_session()
        self.renamed_originals = renamed_originals

    def commit(self, save_space=False, compact=True, threshold=0.1, cleanup_commits=False):
        """Stand festschreiben: im Puffer die eigene Einheit, sonst das Repo (nie compact)."""
        if self.mode == "puffer":
            self.own_unit.commit(adds=self.new_archives, item_keys=self.item_keys, timestamp=self.client_manifest_stamp,
                                 orphans=self.renamed_originals | self.renamed_originals_uncommitted)
            self.new_archives_committed = dict(self.new_archives)
            result = None
        else:
            result = self.repository.commit(compact=False)
        self.renamed_originals |= self.renamed_originals_uncommitted
        self.renamed_originals_uncommitted = set()
        self.dirty = False
        return result

    def __len__(self):
        """Anzahl der Objekte im geöffneten Repo."""
        return len(self.repository)

    def _deny(self, what):
        raise Denied(f"{what} ist für Clients gesperrt; das übernimmt die App.")

    def list(self, limit=None, marker=None):
        """Gesperrt."""
        self._deny("Auflisten aller Objekte")

    def scan(self, limit=None, marker=None):
        """Gesperrt."""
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
            if server.repository is not None:
                _close_quietly(server.repository)
            server.locks.release()
            server.status.remove()
    return 0


if __name__ == "__main__":
    sys.exit(main())
