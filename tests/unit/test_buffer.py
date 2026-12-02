# SPDX-License-Identifier: GPL-3.0-or-later
import fcntl
import io
import os
import tarfile
import threading

import pytest
from borgsrv import buffer

MiB = 1024 * 1024


@pytest.fixture
def buf(tmp_path):
    b = buffer.Buffer(str(tmp_path), size=4 * MiB, extent=MiB)
    assert b.ensure() is True
    yield b
    b.close()


def test_ensure_and_resize(tmp_path, buf):
    assert buf.ready() and buf.count == 4
    assert os.path.getsize(buf.path) == 4 * MiB
    assert buf.ensure() is False, "Puffer hat schon die gewünschte Größe"
    assert buffer.Buffer.existing(str(tmp_path)).size == 4 * MiB
    assert buffer.Buffer.from_config({"buffer": {"work": str(tmp_path), "size": 1}}).size == 4 * MiB
    assert buffer.Buffer.from_config({"buffer": {"work": str(tmp_path / "neu"), "size": 2 * MiB, "extent": MiB}}).size == 2 * MiB
    assert buf.config() == {"work": str(tmp_path), "size": 4 * MiB, "extent": MiB}
    buf.alloc("x")
    with pytest.raises(buffer.BufferStorageError, match="nicht leer"):
        buffer.Buffer(str(tmp_path), size=2 * MiB, extent=MiB).ensure()
    buf.free("x")
    small = buffer.Buffer(str(tmp_path), size=2 * MiB, extent=MiB)
    assert small.ensure() is True and os.path.getsize(small.path) == 2 * MiB
    assert buffer.Buffer.existing(str(tmp_path / "fehlt")) is None


def test_alloc_free_usage(buf):
    assert [buf.alloc("a"), buf.alloc("b"), buf.alloc("a"), buf.alloc("c")] == [0, 1, 2, 3]
    assert buf.alloc("d") is None
    u = buf.usage()
    assert u["used"] == 4 * MiB and u["free"] == 0 and u["units"]["a"] == 2 * MiB
    buf.free("a")
    assert buf.usage()["free"] == 2 * MiB


def test_pread_short(buf):
    with pytest.raises(buffer.BufferStorageError):
        buf.pread(3, MiB - 10, 100 + 10 * MiB)


def test_object_unit_commit_rollback_reload(buf):
    u = buffer.ObjectUnit(buf, "c1-1", client="c1", create=True)
    u.put(b"a" * 32, b"eins")
    u.put(b"b" * 32, b"zwei")
    assert b"a" * 32 in u and u.get(b"a" * 32) == b"eins"
    u.commit(adds={"c1-x": {"id": "00", "time": "t"}}, item_keys=["k"], timestamp="2026", orphans={b"\x01"})
    u.put(b"c" * 32, b"drei")
    u.delete(b"a" * 32)
    u.delete(b"c" * 32)
    assert b"a" * 32 not in u and b"c" * 32 not in u
    assert u.get(b"a" * 32) is None
    assert u.all_ids() == {b"b" * 32}
    u.rollback()
    assert b"a" * 32 in u
    u.delete(b"a" * 32)
    u.commit()
    again = buffer.ObjectUnit(buf, "c1-1")
    assert set(again.committed) == {b"b" * 32}
    assert again.data["orphans"] == ["01"] and again.data["item_keys"] == ["k"]
    assert again.meta["archives"] == ["c1-x"] and again.meta["commits"] == 2
    assert buffer.committed_units(buf, "c1")[0]["uid"] == "c1-1"
    assert buffer.committed_units(buf, "anderer") == []
    s = buffer.pending_summary(buf)
    assert s["c1"]["units"] == 1 and s["c1"]["archives"] == {"c1-x": "t"} and "_extents" in s
    assert u.close() is True and buf.read_meta("c1-1")["state"] == "closed"


def test_object_unit_without_commit_is_dropped(buf):
    u = buffer.ObjectUnit(buf, "u", client="c", create=True)
    u.put(b"x" * 32, b"1")
    assert u.close() is False
    assert buf.units() == [] and buf.usage()["used"] == 0


def test_object_unit_full_and_too_big(buf):
    u = buffer.ObjectUnit(buf, "u", client="c", create=True)
    with pytest.raises(buffer.BufferStorageError, match="größer"):
        u.put(b"x" * 32, b"0" * (2 * MiB))
    for i in range(4):
        u.put(bytes([i]) * 32, b"0" * (MiB - 64))
    with pytest.raises(buffer.BufferFull):
        u.put(b"y" * 32, b"1" * 100)


def test_corrupt_record(buf):
    u = buffer.ObjectUnit(buf, "u", client="c", create=True)
    u.put(b"x" * 32, b"inhalt")
    e, off, n = u.uncommitted[b"x" * 32]
    buf.pwrite(e, off + buffer.RECORD_HEADER.size, b"X")
    with pytest.raises(buffer.BufferStorageError, match="beschädigt"):
        u.get(b"x" * 32)


def test_units_listing(buf):
    buf.create_unit("tot", {"type": "session", "state": "open", "pid": 999999999, "created": "2"})
    buf.create_unit("lebt", {"type": "session", "state": "open", "pid": os.getpid(), "created": "1"})
    os.makedirs(buf.unit_dir("ohne-meta"))
    us = buf.units()
    assert [m["uid"] for m in us] == ["lebt", "tot"]
    assert [m["alive"] for m in us] == [True, False]
    assert buffer._pid_alive(None) is False and buffer._pid_alive(1) is True
    buf.remove_unit("tot")
    assert [m["uid"] for m in buf.units()] == ["lebt"]


def test_blob_roundtrip_as_tar(buf):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as t:
        data = os.urandom(int(1.5 * MiB))
        ti = tarfile.TarInfo("gross.bin")
        ti.size = len(data)
        t.addfile(ti, io.BytesIO(data))
    blob = raw.getvalue()
    w = buffer.BlobWriter(buf, "ha-1", {"backup_id": "b1"})
    for i in range(0, len(blob), 300000):
        w.write(blob[i:i + 300000])
    w.finish({"meta": {"name": "x"}})
    meta = buf.read_meta("ha-1")
    assert meta["state"] == "complete" and meta["size"] == len(blob) and len(meta["extents"]) == 2
    r = buffer.BlobReader(buf, meta)
    assert r.readable() and r.seekable()
    assert r.read(10) == blob[:10] and r.tell() == 10
    r.seek(-10, io.SEEK_END)
    assert r.read() == blob[-10:]
    assert r.read(5) == b""
    r.seek(5)
    r.seek(5, io.SEEK_CUR)
    assert r.read(None)[:5] == blob[10:15]
    r.seek(-99)
    assert r.tell() == 0
    with tarfile.open(fileobj=io.BufferedReader(buffer.BlobReader(buf, meta)), mode="r:") as t:
        assert t.extractfile("gross.bin").read() == data
    w2 = buffer.BlobWriter(buf, "ha-2", {})
    w2.write(b"abc")
    w2.abort()
    assert buf.read_meta("ha-2") is None


def test_blob_waits_then_gives_up(buf, monkeypatch):
    for i in range(4):
        buf.alloc(f"x{i}")
    monkeypatch.setattr(buffer.time, "sleep", lambda s: None)
    waited = []
    w = buffer.BlobWriter(buf, "ha", {}, wait_seconds=0, on_wait=lambda: waited.append(1))
    with pytest.raises(buffer.BufferFull):
        w.write(b"x")
    w = buffer.BlobWriter(buf, "ha2", {}, wait_seconds=60, on_wait=lambda: (waited.append(2), buf.free("x0")))
    w.write(b"x")
    assert waited[-1] == 2 and w.extents == [0]


def test_flocked(tmp_path):
    p = str(tmp_path / "l")
    with buffer.flocked(p, fcntl.LOCK_EX):
        with pytest.raises(TimeoutError):
            with buffer.flocked(p, fcntl.LOCK_EX, timeout=0):
                pass
        waited = []
        done = threading.Event()

        def other():
            with buffer.flocked(p, fcntl.LOCK_SH, poll=0.01, on_wait=lambda: waited.append(1)):
                done.set()
        t = threading.Thread(target=other)
        t.start()
        assert not done.wait(0.1)
    t.join(5)
    assert done.is_set() and waited == [1]
