# SPDX-License-Identifier: GPL-3.0-or-later
import datetime as dt
import os
from types import SimpleNamespace

import pytest
from borgsrv import (
    archivestatus,
    buffer,
    maintenance,
    naming,
    repo,
    store,
    transfer,
    util,
)
from borgsrv.usage import Usage
from conftest import borg_create, make_source

TPL = naming.DEFAULT_TEMPLATE


# Belegung ---------------------------------------------------------------------------

def test_usage_db_groups(mounted, borg_repo):
    u = Usage()
    with u.dblock:
        u._open()
        u._open()       # schon offen
    a = u.add("A", [(b"\x01" * 8, 10), (b"\x02" * 8, 20)])
    b = u.add("B", [(b"\x02" * 8, 20), (b"\x03" * 8, 5), (b"\x03" * 8, 5)])
    items = [{"name": "a", "content": "A", "client": "x"}, {"name": "a2", "content": "A", "client": "y"},
             {"name": "b", "content": "B", "client": "x"}, {"name": "c", "content": "C", "client": "x"}]
    snap = u.snapshot(items)
    assert snap["per_archive"]["b"] == {"exclusive": 5, "shared": 20}
    assert snap["per_archive"]["a"] == {"exclusive": 0, "shared": 30}       # Inhalt doppelt (umbenannt)
    assert snap["per_client"]["x"]["missing"] == 1 and snap["missing"] == ["c"]
    assert snap["total"] == 35
    assert u.freed(items, ["b"]) == 5
    assert u.freed(items, ["a", "a2", "b"]) == 35
    assert u.freed(items, ["c"]) is None
    u.remove(a)
    snap = u.snapshot(items)
    assert snap["total"] == 25 and snap["per_archive"]["b"] == {"exclusive": 25, "shared": 0}
    u.remove(b)
    assert u.snapshot(items)["total"] == 0
    u.close(pause=True)
    with pytest.raises(RuntimeError):
        u.add("D", [])
    with pytest.raises(RuntimeError):
        u.remove(1)
    u.resume()
    assert not u.paused and u.wake_event.is_set()


def test_usage_rollback_on_error(mounted, borg_repo):
    u = Usage()
    with u.dblock:
        u._open()

    def bad():
        yield (b"\x01" * 8, 1)
        raise ValueError("kaputt")
    with pytest.raises(ValueError):
        u.add("A", bad())
    assert u.snapshot([])["total"] == 0
    u.close()


def test_usage_sync_reads_archives(mounted, borg_repo):
    src = make_source(None, {"a": os.urandom(50000), "b": "gemeinsam"})
    borg_create("x-2026-01-01-00-00-00", src)
    src2 = make_source(None, {"b": "gemeinsam", "c": os.urandom(30000)})
    borg_create("y-2026-01-01-00-00-00", src2)
    items = repo.archives(force=True, template=TPL, clients=["x", "y"])
    u = Usage()
    changes = []
    u.sync(items, on_change=lambda: changes.append(1))
    snap = u.snapshot(items)
    assert snap["missing"] == [] and snap["per_client"]["x"]["exclusive"] > 40000
    assert snap["per_client"]["y"]["shared"] > 0 and changes
    # gelöschtes Archiv wird ohne Lesen ausgetragen
    u.sync(items[1:], on_change=lambda: changes.append(2))
    assert 2 in changes and len(u.snapshot(items)["archives"]) == 1
    # kaputtes Archiv: Fehler gemerkt, nicht erneut versucht
    bad = [dict(items[0], id="00" * 32, content="zzz")]
    u.sync(bad)
    assert u.state["error"] and u.failed == {"zzz": "00" * 32}
    u.sync(None)
    u.close(pause=True)
    u.sync(items)                      # pausiert: nichts
    u.close()


def test_usage_read_detects_change(mounted, borg_repo):
    borg_create("x-2026-01-01-00-00-00", make_source(None, {"a": "1"}))
    items = repo.archives(force=True, template=TPL)
    u = Usage()
    with u.dblock:
        u._open()
    with pytest.raises(RuntimeError, match="geändert"):
        u._read(dict(items[0], content="anders"))
    u.close()


def test_usage_worker_stops(mounted):
    import threading
    u = Usage()
    stop = threading.Event()
    calls = []

    def items():
        calls.append(1)
        stop.set()
        raise RuntimeError("weg")
    u.wake()
    u.worker(items, None, stop)
    assert calls == [1] and u.state["error"] == "weg"


# Status je Client --------------------------------------------------------------------

def test_repos_status_and_overdue(mounted, borg_repo, ssh_key, monkeypatch):
    st = store.Store()
    st.upsert({"name": "x", "public_key": ssh_key, "overdue_hours": 1})
    borg_create("x-2020-01-01-00-00-00", make_source(None, {"a": "1"}), timestamp="2020-01-01T00:00:00")
    borg_create("x-2020-01-02-00-00-00.checkpoint", make_source(None, {"a": "2"}))
    monkeypatch.setattr(transfer, "status", lambda: {
        "clients": {"x": {"units": 1, "bytes": 7, "archives": {"x-2099-01-01-00-00-00": "2099-01-01T00:00:00",
                                                               "x-1.checkpoint": None}}},
        "transferring": "x"})
    rs = archivestatus.ArchiveStatus(st)
    out = rs.refresh(force=True)["x"]
    assert out["archives"] == 1 and out["checkpoints"] == 1
    assert out["buffered"] == {"archives": 1, "checkpoints": 1, "bytes": 7,
                               "names": ["x-1.checkpoint", "x-2099-01-01-00-00-00"]}
    assert out["last_buffered"] and out["transferring"] and not out["overdue"]
    assert rs.client_archives("x")[0]["name"] == "x-2020-01-01-00-00-00"
    assert rs.size > 0
    monkeypatch.setattr(transfer, "status", lambda: 1 / 0)
    monkeypatch.setattr(archivestatus.usage.tracker, "snapshot", lambda items: 1 / 0)
    out = rs.status()["x"]
    assert out["overdue"] and out["buffered"] is None and out["space"] is None
    monkeypatch.setattr(util, "is_mounted", lambda: False)
    rs.refresh()
    assert rs.error == "Platte nicht eingehängt." and rs.status()["x"]["state"] == "fehler"
    monkeypatch.setattr(util, "is_mounted", lambda: True)
    monkeypatch.setattr(repo, "archives", lambda **kw: (_ for _ in ()).throw(repo.RepoError("kaputt")))
    rs.refresh()
    assert rs.error == "kaputt"
    assert archivestatus.overdue({"overdue_hours": 0}, {}) is False
    assert archivestatus.overdue({"overdue_hours": 1}, {}) is False
    assert archivestatus.overdue({"overdue_hours": 1, "created_at": util.iso(util.now())}, {}) is False


# Wartung ------------------------------------------------------------------------------

def _arch(name, days_ago):
    t = util.now() - dt.timedelta(days=days_ago)
    return {"name": name, "id": name, "time": t.isoformat(), "client": "x"}


def test_prune_selection():
    items = [_arch(f"x-{i}", i) for i in range(1, 30)] + [_arch("x-cp.checkpoint", 0), _arch("x-old.checkpoint", 40)]
    gone = maintenance.prune_selection(items, {"daily": 7}, "")
    assert "x-cp.checkpoint" not in gone and "x-old.checkpoint" in gone
    assert "x-1" not in gone and "x-20" in gone
    assert "x-20" not in maintenance.prune_selection(items, {}, "30d")


def test_prune_compact_check(mounted, borg_repo, monkeypatch):
    src = make_source(None, {"a": "1"})
    for i in range(3):
        borg_create(f"x-2026-01-0{i + 1}-00-00-00", src, timestamp=f"2026-01-0{i + 1}T12:00:00")
    archives = repo.archives(force=True, template=TPL, clients=["x"])
    assert maintenance.prune({"name": "x", "retention": "alle"}, archives)["message"] == "alles behalten"
    res = maintenance.prune({"name": "x", "retention": "custom", "keep": {"daily": 1}}, archives)
    assert res["state"] == "ok" and res["message"] == "2 gelöscht"
    assert len(repo.archives(force=True)) == 1
    b = buffer.Buffer(repo.WORK, 16 * 2**20, 4 * 2**20)
    b.ensure()
    assert maintenance.compact() is None
    assert maintenance.check(False) is None
    assert maintenance.check(True) is None
    monkeypatch.setattr(repo, "write", lambda *a, **kw: SimpleNamespace(returncode=2, stdout="", stderr="weg"))
    assert maintenance.compact() == "compact: weg"
    assert maintenance.check(False) == "check: weg"
    assert maintenance.prune({"name": "x", "retention": "custom", "keep": {"daily": 1}},
                         [_arch("x-a", 1), _arch("x-b", 2)])["state"] == "fehler"
    monkeypatch.setattr(maintenance.buffer, "flocked", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError()))
    assert maintenance.compact() == maintenance.DEFERRED


def test_save_maintenance(mounted):
    d = maintenance.save_maintenance([{"name": "x", "state": "ok"}], {"state": "ok"})
    assert d["state"] == "ok" and d["last_run"]
    d = maintenance.save_maintenance([{"name": "y", "state": "fehler"}], {"state": "ok"})
    assert d["state"] == "fehler" and set(d["repos"]) == {"x", "y"}
