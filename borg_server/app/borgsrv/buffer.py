# SPDX-License-Identifier: GPL-3.0-or-later
"""Puffer auf der Backup-Platte: eine fest reservierte Datei fester Größe.

Clients (über den Wächter) und Home Assistant schreiben nicht direkt ins Repo,
sondern in diesen Puffer; die App überträgt fertige Stände ins Repo, sobald es
frei ist. Die Datei wird einmal am Stück angelegt und nie vergrößert oder
freigegeben, so entstehen zwischen den Segmenten des Repos keine Lücken.

Aufbau
- ``puffer.bin``: die Datei, aufgeteilt in gleich große Blöcke (Extents).
- ``puffer/table.json``: welcher Block gehört welcher Einheit (unter flock).
- ``puffer/units/<uid>/``: je Einheit ``meta.json`` und (bei Client-Sitzungen)
  ``index.json`` mit dem zuletzt festgeschriebenen Stand.

Einheiten
- ``session``: Objekte einer Client-Sitzung (Datensätze ``Kopf + Daten``).
  Fest ist nur, was mit ``commit`` in ``index.json`` steht; der Rest geht bei
  einem Abbruch verloren, genau wie bei borg selbst.
- ``blob``: ein hochgeladenes Home-Assistant-Backup am Stück.

Läuft als root (App) und als borg (Wächter); alles, was hier angelegt wird,
gehört borg.
"""

import errno
import fcntl
import io
import json
import os
import pwd
import shutil
import struct
import time
import zlib
from contextlib import contextmanager

from .i18n import tr

DEFAULT_SIZE = 20 * 1024 ** 3
DEFAULT_EXTENT = 64 * 1024 ** 2
OWNER = "borg"
RECORD_HEADER = struct.Struct("<4sII")
RECORD_MAGIC = b"BSO1"


class BufferFull(Exception):
    pass


class BufferStorageError(Exception):
    pass


def _ids():
    try:
        p = pwd.getpwnam(OWNER)
        return p.pw_uid, p.pw_gid
    except KeyError:
        return None


def _own(path):
    if os.geteuid() == 0:
        ids = _ids()
        if ids:
            os.chown(path, *ids)


def _write_json(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o640)
    _own(tmp)
    os.replace(tmp, path)


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, ValueError, TypeError):
        return False
    except PermissionError:
        return True
    return True


@contextmanager
def flocked(path, mode=fcntl.LOCK_EX, timeout=None, poll=1.0, on_wait=None):
    """Datei-Sperre über Prozesse hinweg; timeout None = warten bis frei, 0 = nicht warten."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o660)
    try:
        _own(path)
    except OSError:
        pass
    try:
        wait_for_flock(fd, mode, timeout, poll, on_wait, path)
        yield fd
    finally:
        os.close(fd)


def wait_for_flock(fd, mode, timeout=None, poll=1.0, on_wait=None, name=None):
    """flock auf ``fd`` nehmen; ``on_wait`` einmal, sobald gewartet wird; TimeoutError nach ``timeout`` s."""
    start = time.monotonic()
    waited = False
    while True:
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
            return
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EACCES):
                raise
            if timeout is not None and time.monotonic() - start >= timeout:
                raise TimeoutError(name) from None
            if not waited and on_wait:
                on_wait()
            waited = True
            time.sleep(poll)


class Buffer:
    def __init__(self, work, size=None, extent=None):
        self.work = work
        self.path = os.path.join(work, "puffer.bin")
        self.dir = os.path.join(work, "puffer")
        self.size = int(size or DEFAULT_SIZE)
        self.extent = int(extent or DEFAULT_EXTENT)
        self.count = self.size // self.extent
        self.table_path = os.path.join(self.dir, "table.json")
        self.lock_path = os.path.join(self.dir, "table.lock")
        self.gate_path = os.path.join(work, "gate.lock")
        self._fd = None

    @classmethod
    def from_config(cls, cfg):
        """Größe aus der Belegungstabelle (gilt), sonst aus der Konfiguration."""
        b = cfg.get("buffer") or {}
        return cls.existing(b["work"]) or cls(b["work"], b.get("size"), b.get("extent"))

    @classmethod
    def existing(cls, work):
        t = _read_json(os.path.join(work, "puffer", "table.json"), None)
        if t and t.get("size") and t.get("extent") and os.path.exists(os.path.join(work, "puffer.bin")):
            return cls(work, t["size"], t["extent"])
        return None

    def config(self):
        return {"work": self.work, "size": self.size, "extent": self.extent}

    def ensure(self):
        """Datei und Verzeichnisse anlegen (App, beim Start). Größe nur ändern, wenn der Puffer leer ist."""
        for d in (self.dir, os.path.join(self.dir, "units"), os.path.join(self.dir, "clients")):
            os.makedirs(d, exist_ok=True)
            os.chmod(d, 0o750)
            _own(d)
        self.ensure_files()
        with self._table() as t:
            if os.path.exists(self.path) and os.path.getsize(self.path) == self.size and len(t["owners"]) == self.count:
                return False
            if any(t["owners"]) and os.path.exists(self.path):
                raise BufferStorageError(tr("Puffergröße geändert, aber der Puffer ist nicht leer."))
            if os.path.exists(self.path):
                os.unlink(self.path)
            tmp = self.path + ".new"
            fd = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o640)
            try:
                os.posix_fallocate(fd, 0, self.size)
                os.fsync(fd)
            finally:
                os.close(fd)
            _own(tmp)
            os.replace(tmp, self.path)
            t["owners"] = [None] * self.count
            t["size"], t["extent"] = self.size, self.extent
        return True

    def ensure_files(self):
        """Sperrdateien vorab anlegen, damit sie borg gehören (Wächter läuft als borg)."""
        for p in (self.gate_path, self.lock_path):
            if not os.path.exists(p):
                os.close(os.open(p, os.O_RDWR | os.O_CREAT, 0o660))
            _own(p)

    def ready(self):
        return os.path.exists(self.path) and os.path.exists(self.table_path)

    @contextmanager
    def _table(self):
        with flocked(self.lock_path):
            t = _read_json(self.table_path, None) or {"owners": [None] * self.count}
            before = json.dumps(t, sort_keys=True)
            yield t
            if json.dumps(t, sort_keys=True) != before:
                _write_json(self.table_path, t)

    def alloc(self, uid):
        with self._table() as t:
            for i, o in enumerate(t["owners"]):
                if o is None:
                    t["owners"][i] = uid
                    return i
        return None

    def free(self, uid):
        with self._table() as t:
            t["owners"] = [None if o == uid else o for o in t["owners"]]

    def usage(self):
        t = _read_json(self.table_path, None) or {"owners": []}
        used = sum(1 for o in t["owners"] if o)
        per = {}
        for o in t["owners"]:
            if o:
                per[o] = per.get(o, 0) + self.extent
        return {"size": self.size, "used": used * self.extent, "free": (len(t["owners"]) - used) * self.extent,
                "units": per}

    def _file(self):
        if self._fd is None:
            self._fd = os.open(self.path, os.O_RDWR)
        return self._fd

    def pwrite(self, extent, offset, data):
        pos = extent * self.extent + offset
        view = memoryview(data)
        while view:
            n = os.pwrite(self._file(), view, pos)
            view, pos = view[n:], pos + n

    def pread(self, extent, offset, n):
        pos = extent * self.extent + offset
        out = bytearray()
        while len(out) < n:
            chunk = os.pread(self._file(), n - len(out), pos + len(out))
            if not chunk:
                raise BufferStorageError(tr("Puffer kürzer als erwartet."))
            out += chunk
        return bytes(out)

    def sync(self):
        if self._fd is not None:
            os.fdatasync(self._fd)

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def unit_dir(self, uid):
        return os.path.join(self.dir, "units", uid)

    def create_unit(self, uid, meta):
        d = self.unit_dir(uid)
        os.makedirs(d, exist_ok=True)
        os.chmod(d, 0o750)
        _own(d)
        self.write_meta(uid, meta)

    def write_meta(self, uid, meta):
        _write_json(os.path.join(self.unit_dir(uid), "meta.json"), meta)

    def read_meta(self, uid):
        return _read_json(os.path.join(self.unit_dir(uid), "meta.json"), None)

    def read_index(self, uid):
        return _read_json(os.path.join(self.unit_dir(uid), "index.json"), None)

    def write_index(self, uid, index):
        _write_json(os.path.join(self.unit_dir(uid), "index.json"), index)

    def units(self):
        root = os.path.join(self.dir, "units")
        out = []
        try:
            names = sorted(os.listdir(root))
        except FileNotFoundError:
            return out
        for uid in names:
            m = self.read_meta(uid)
            if m:
                m["uid"] = uid
                m["alive"] = _pid_alive(m.get("pid")) if m.get("state") in ("open", "writing") else False
                out.append(m)
        return sorted(out, key=lambda m: (m.get("created") or "", m["uid"]))

    def remove_unit(self, uid):
        self.free(uid)
        shutil.rmtree(self.unit_dir(uid), ignore_errors=True)

    def client_lock(self, client):
        return os.path.join(self.dir, "clients", f"{client}.lock")


def committed_units(buf, client=None):
    """Festgeschriebene Client-Einheiten (älteste zuerst), optional nur eines Clients."""
    return [m for m in buf.units() if m.get("type") == "session" and m.get("commits", 0) > 0
            and (client is None or m.get("client") == client)]


def pending_summary(buf):
    """Je Client: Einheiten und Bytes, die noch nicht im Repo sind (für die Anzeige)."""
    out = {}
    usage = buf.usage()["units"]
    for m in buf.units():
        if m.get("type") == "session" and m.get("commits", 0) > 0:
            c = out.setdefault(m["client"], {"units": 0, "bytes": 0, "archives": {}})
            c["units"] += 1
            c["bytes"] += m.get("bytes", 0)
            c["archives"].update(m.get("archive_times") or {n: None for n in m.get("archives") or []})
    out["_extents"] = usage
    return out


class ObjectUnit:
    """Objekte einer Client-Sitzung im Puffer."""

    def __init__(self, buf, uid, client=None, create=False):
        self.buf = buf
        self.uid = uid
        self.committed = {}
        self.uncommitted = {}
        self.deleted_since_commit = set()
        self.extents = []
        self.write_position = None
        if create:
            self.meta = {"type": "session", "client": client, "pid": os.getpid(), "state": "open", "commits": 0,
                         "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "bytes": 0, "archives": []}
            buf.create_unit(uid, self.meta)
            self.data = {"objects": {}, "adds": {}, "item_keys": []}
        else:
            self.meta = buf.read_meta(uid) or {}
            self.data = buf.read_index(uid) or {"objects": {}, "adds": {}, "item_keys": []}
            self.committed = {bytes.fromhex(k): tuple(v) for k, v in self.data["objects"].items()}

    def _extent_with_room(self, need):
        if need > self.buf.extent:
            raise BufferStorageError(tr("Objekt größer als ein Pufferblock."))
        if self.write_position and self.write_position[1] + need <= self.buf.extent:
            return self.write_position
        e = self.buf.alloc(self.uid)
        if e is None:
            raise BufferFull()
        self.extents.append(e)
        self.write_position = (e, 0)
        return self.write_position

    def put(self, id, data):
        rec = RECORD_HEADER.pack(RECORD_MAGIC, len(data), zlib.crc32(data))
        need = len(rec) + len(data)
        e, off = self._extent_with_room(need)
        self.buf.pwrite(e, off, rec + bytes(data))
        self.write_position = (e, off + need)
        self.uncommitted[id] = (e, off, len(data))
        self.deleted_since_commit.discard(id)
        self.meta["bytes"] = self.meta.get("bytes", 0) + len(data)

    def _location(self, id):
        if id in self.uncommitted:
            return self.uncommitted[id]
        if id in self.deleted_since_commit:
            return None
        return self.committed.get(id)

    def __contains__(self, id):
        return self._location(id) is not None

    def get(self, id):
        loc = self._location(id)
        if loc is None:
            return None
        return read_record(self.buf, *loc)

    def delete(self, id):
        if id in self.uncommitted:
            del self.uncommitted[id]
        if id in self.committed:
            self.deleted_since_commit.add(id)

    def all_ids(self):
        ids = (set(self.committed) - self.deleted_since_commit) | set(self.uncommitted)
        return ids

    def commit(self, adds=None, item_keys=None, timestamp=None, orphans=None):
        """Stand festschreiben: Daten auf die Platte, dann den Index atomar ersetzen."""
        self.buf.sync()
        for id in self.deleted_since_commit:
            self.committed.pop(id, None)
        self.committed.update(self.uncommitted)
        self.uncommitted, self.deleted_since_commit = {}, set()
        if adds is not None:
            self.data["adds"] = adds
        if item_keys is not None:
            self.data["item_keys"] = sorted(set(self.data.get("item_keys", [])) | set(item_keys))
        if timestamp:
            self.data["timestamp"] = max(self.data.get("timestamp", ""), timestamp)
        if orphans is not None:
            self.data["orphans"] = sorted(i.hex() for i in orphans)
        self.data["objects"] = {k.hex(): list(v) for k, v in self.committed.items()}
        self.buf.write_index(self.uid, self.data)
        self.meta["commits"] = self.meta.get("commits", 0) + 1
        self.meta["archives"] = sorted(self.data["adds"])
        self.meta["archive_times"] = {n: a.get("time") for n, a in self.data["adds"].items()}
        self.buf.write_meta(self.uid, self.meta)

    def rollback(self):
        self.uncommitted, self.deleted_since_commit = {}, set()

    def close(self):
        """Sitzungsende: ohne festen Stand verwerfen, sonst zur Übertragung freigeben."""
        if self.meta.get("commits", 0) == 0:
            self.buf.remove_unit(self.uid)
            return False
        self.meta["state"] = "closed"
        self.buf.write_meta(self.uid, self.meta)
        return True


def read_record(buf, e, off, n):
    raw = buf.pread(e, off, RECORD_HEADER.size + n)
    magic, length, crc = RECORD_HEADER.unpack_from(raw)
    data = raw[RECORD_HEADER.size:]
    if magic != RECORD_MAGIC or length != n or zlib.crc32(data) != crc:
        raise BufferStorageError(tr("Pufferdatensatz beschädigt (Block {block}, Offset {offset}).", block=e, offset=off))
    return data


class BlobWriter:
    """Hochgeladenes Home-Assistant-Backup am Stück in den Puffer schreiben."""

    def __init__(self, buf, uid, meta, wait_seconds=1800, on_wait=None):
        self.buf = buf
        self.uid = uid
        self.wait_seconds = wait_seconds
        self.on_wait = on_wait
        self.extents = []
        self.size = 0
        self.meta = {"type": "blob", "pid": os.getpid(), "state": "writing", "extents": [], "size": 0,
                     "created": time.strftime("%Y-%m-%dT%H:%M:%S"), **meta}
        buf.create_unit(uid, self.meta)

    def _extent(self):
        start = time.monotonic()
        warned = False
        while True:
            e = self.buf.alloc(self.uid)
            if e is not None:
                self.extents.append(e)
                return e
            if time.monotonic() - start > self.wait_seconds:
                raise BufferFull()
            if not warned and self.on_wait:
                self.on_wait()
                warned = True
            time.sleep(2)

    def write(self, data):
        view = memoryview(data)
        while view:
            off = self.size % self.buf.extent
            if off == 0 and len(self.extents) * self.buf.extent <= self.size:
                self._extent()
            e = self.extents[-1]
            n = min(len(view), self.buf.extent - off)
            self.buf.pwrite(e, off, view[:n])
            self.size += n
            view = view[n:]

    def finish(self, extra):
        self.buf.sync()
        self.meta.update(extra, state="complete", extents=self.extents, size=self.size)
        self.buf.write_meta(self.uid, self.meta)

    def abort(self):
        self.buf.remove_unit(self.uid)


class BlobReader(io.RawIOBase):
    """Gepuffertes Backup wie eine Datei lesen (seekbar, für tarfile)."""

    def __init__(self, buf, meta):
        super().__init__()
        self.buf = buf
        self.extents = meta["extents"]
        self.length = meta["size"]
        self.pos = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_SET:
            self.pos = offset
        elif whence == io.SEEK_CUR:
            self.pos += offset
        else:
            self.pos = self.length + offset
        self.pos = max(0, self.pos)
        return self.pos

    def readinto(self, b):
        if self.pos >= self.length:
            return 0
        i, off = divmod(self.pos, self.buf.extent)
        n = min(len(b), self.buf.extent - off, self.length - self.pos)
        data = self.buf.pread(self.extents[i], off, n)
        b[:n] = data
        self.pos += n
        return n

    def read(self, size=-1):
        if size is None or size < 0:
            size = self.length - self.pos
        out = bytearray()
        while len(out) < size:
            chunk = bytearray(min(size - len(out), 4 * 1024 * 1024))
            n = self.readinto(chunk)
            if not n:
                break
            out += chunk[:n]
        return bytes(out)
