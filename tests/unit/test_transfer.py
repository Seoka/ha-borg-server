# SPDX-License-Identifier: GPL-3.0-or-later
import os
import threading

from borgsrv import buffer, repo, transfer, util

MiB = 1024 * 1024


def test_prepare_resize_and_limits(borg_repo, monkeypatch):
    monkeypatch.setattr(transfer, "EXTENT", 4 * MiB)
    monkeypatch.setattr(transfer, "TEST_SIZE", 0)
    transfer.configure(lambda: 1, lambda: resized.append(1))
    resized = []
    size, why = transfer.wanted()
    assert size == 2**30 or why                 # 1 GiB oder durch freien Platz begrenzt
    monkeypatch.setattr(transfer, "TEST_SIZE", 16 * MiB)
    transfer.prepare()
    b = transfer.get()
    assert b.size == 16 * MiB and transfer.config()["size"] == 16 * MiB
    # neue Größe, Puffer nicht leer: erst später
    b.create_unit("u", {"type": "session", "client": "c", "commits": 1})
    monkeypatch.setattr(transfer, "TEST_SIZE", 24 * MiB)
    transfer.prepare()
    transfer.maybe_resize()
    assert transfer.get().size == 16 * MiB
    b.remove_unit("u")
    transfer.maybe_resize()
    assert transfer.get().size == 24 * MiB and resized == [1]
    transfer.maybe_resize()                     # passt schon
    # zu wenig Platz
    monkeypatch.setattr(transfer, "TEST_SIZE", 4 * MiB)
    transfer.prepare()
    monkeypatch.setattr(transfer.os, "statvfs", lambda p: (_ for _ in ()).throw(OSError()))
    assert transfer.wanted(0)[0] == 4 * MiB


def test_prepare_drops_incomplete_blobs_and_create_error(borg_repo, monkeypatch):
    monkeypatch.setattr(transfer, "EXTENT", 4 * MiB)
    monkeypatch.setattr(transfer, "TEST_SIZE", 16 * MiB)
    transfer.prepare()
    b = transfer.get()
    buffer.BlobWriter(b, "ha-x", {"backup_id": "x"})
    transfer.prepare()
    assert b.units() == []
    monkeypatch.setattr(buffer.Buffer, "ensure", lambda self: (_ for _ in ()).throw(OSError("voll")))
    assert transfer._create(buffer.Buffer(repo.WORK, 16 * MiB, 4 * MiB)) is False


def test_status_without_buffer(mounted):
    st = transfer.status()
    assert st["size"] == 0 and st["clients"] == {}
    transfer.run_once(lambda: None)


def test_run_once_skips_busy_and_cleans_empty(borg_repo, monkeypatch):
    monkeypatch.setattr(transfer, "EXTENT", 4 * MiB)
    monkeypatch.setattr(transfer, "TEST_SIZE", 16 * MiB)
    transfer.prepare()
    b = transfer.get()
    b.create_unit("leer", {"type": "session", "client": "a", "commits": 0})
    b.create_unit("busy", {"type": "session", "client": "b", "commits": 1})
    with buffer.flocked(b.client_lock("b")):
        transfer.run_once(lambda: None)
    assert [m["uid"] for m in b.units()] == ["busy"]
    monkeypatch.setattr("time.sleep", lambda s: None)
    with buffer.flocked(b.client_lock("b")):
        assert transfer.drain(timeout=0) is False


def test_worker_loop(mounted, monkeypatch):
    stop = threading.Event()
    calls = []
    monkeypatch.setattr(transfer.repo, "exists", lambda: True)
    monkeypatch.setattr(transfer, "run_once", lambda cb: (calls.append(1), 1 / 0))
    monkeypatch.setattr(transfer._wake, "wait", lambda t: stop.set())
    transfer.wake()
    transfer.worker(lambda: None, stop)
    assert calls == [1] and transfer.transferring() is None
    assert os.path.isdir(util.MOUNT_POINT)
