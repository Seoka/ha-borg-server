# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
import time

import pytest
from borgsrv import naming, repo, util
from conftest import as_borg, borg_create, make_source


def test_ensure_creates_once(borg_repo):
    assert repo.exists()
    assert oct(os.stat(borg_repo).st_mode & 0o777) == "0o700"
    repo.ensure(naming.DEFAULT_TEMPLATE, [])        # vorhanden: nichts
    assert repo.archives() == []
    assert repo.total_size() > 0
    assert repo.stamp() is not None


def test_ensure_fails_cleanly(mounted, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(repo.util, "borg", lambda *a, **kw: SimpleNamespace(returncode=2, stdout="", stderr="Platform: x\nkaputt\nBorg: 1.4\n"))
    with pytest.raises(repo.RepoError, match="kaputt"):
        repo.ensure(naming.DEFAULT_TEMPLATE, [])
    assert not os.path.exists(repo.REPO)


def test_migrates_old_single_repos(mounted, tmp_path):
    """Bis 0.4.6 hatte jeder Client ein Repo: das größte wird das gemeinsame, Archive nach Schema benannt."""
    os.makedirs(repo.WORK, exist_ok=True)
    old = os.path.join(util.MOUNT_POINT, "repos")
    os.makedirs(old)
    os.chown(old, *repo.borg_ids())
    src = make_source(tmp_path, {"a.txt": "alt"})
    for client, n in (("seoka", 2), ("klein", 1)):
        path = os.path.join(old, client)
        assert util.borg(["init", "--encryption=none", path]).returncode == 0
        for i in range(n):
            r = util.borg(["create", "--timestamp", f"2020-12-3{i}T23:45:3{i}", f"{path}::regular_{i}", src])
            assert r.returncode == 0, r.stderr
    repo.ensure(naming.DEFAULT_TEMPLATE, ["seoka"])
    assert not os.path.exists(os.path.join(old, "seoka")) and os.path.exists(os.path.join(old, "klein"))
    names = [a["name"] for a in repo.archives(template=naming.DEFAULT_TEMPLATE)]
    assert names == ["seoka-2020-12-31-00-45-30", "seoka-2021-01-01-00-45-31"]   # Ortszeit (Berlin)


def test_archives_cache_and_rename(borg_repo, tmp_path):
    src = make_source(tmp_path, {"x": "1"})
    borg_create("seoka-2026-01-01-10-00-00", src, timestamp="2026-01-01T09:00:00")
    borg_create("seoka-2026-01-01-10-00-00.checkpoint", src, timestamp="2026-01-01T09:30:00")
    borg_create("fremd", src, timestamp="2026-01-02T09:00:00")
    items = repo.archives(template=naming.DEFAULT_TEMPLATE, clients=["seoka"])
    assert [(a["client"], a["checkpoint"]) for a in items] == [("seoka", False), ("seoka", True), (None, False)]
    assert items[0]["size"] > 0 and items[0]["content"] and items[0]["time_end"]
    assert repo.archives(template=naming.DEFAULT_TEMPLATE, clients=["seoka"]) is items      # aus dem Zwischenspeicher
    tpl = "{clientname}_{now:YYYYMMDD}_{counter:2}"
    n = repo.rename_all(tpl, old_template=naming.DEFAULT_TEMPLATE, clients=["seoka"])
    assert n == 2
    names = [a["name"] for a in repo.archives(template=tpl, clients=["seoka"])]
    assert names == ["seoka_20260101_01", "seoka_20260101_01.checkpoint", "fremd"]
    assert repo.rename_all(tpl, old_template=tpl, clients=["seoka"]) == 0


def test_archives_without_repo_and_error(mounted, monkeypatch):
    assert repo.archives() == []
    os.makedirs(repo.REPO)
    open(os.path.join(repo.REPO, "config"), "w").close()
    with pytest.raises(repo.RepoError, match="Archivliste"):
        repo.archives(force=True)


def test_rename_error(borg_repo, tmp_path, monkeypatch):
    borg_create("seoka-2026-01-01-10-00-00", make_source(tmp_path, {"x": "1"}))
    from types import SimpleNamespace
    monkeypatch.setattr(repo, "write", lambda *a, **kw: SimpleNamespace(returncode=2, stdout="", stderr="gesperrt"))
    with pytest.raises(repo.RepoError, match="gesperrt"):
        repo.rename_all("{clientname}_{now:YYYY}", old_template=naming.DEFAULT_TEMPLATE)


def test_stale_locks(borg_repo):
    assert repo.clear_stale_locks() is None
    os.makedirs(os.path.join(borg_repo, "lock.exclusive"))
    open(os.path.join(borg_repo, "lock.exclusive", "host@123"), "w").close()
    open(os.path.join(borg_repo, "lock.roster"), "w").write("{}")
    as_root_owned = ["lock.exclusive", "lock.exclusive/host@123", "lock.roster"]
    for p in as_root_owned:
        os.chown(os.path.join(borg_repo, p), *repo.borg_ids())
    assert repo.clear_stale_locks() == ["host@123"]
    assert not os.path.exists(os.path.join(borg_repo, "lock.exclusive"))
    open(os.path.join(borg_repo, "lock.roster"), "w").write("{}")
    os.chown(os.path.join(borg_repo, "lock.roster"), *repo.borg_ids())
    assert repo.clear_stale_locks() == ["unbekannt"]
    from types import SimpleNamespace
    open(os.path.join(borg_repo, "lock.roster"), "w").write("{}")
    import borgsrv.repo as r
    orig = r.util.borg
    r.util.borg = lambda *a, **kw: SimpleNamespace(returncode=2, stdout="", stderr="nein")
    try:
        with pytest.raises(repo.RepoError, match="nein"):
            repo.clear_stale_locks()
    finally:
        r.util.borg = orig


def test_serve_config_and_sessions(borg_repo):
    repo.write_serve_config("{clientname}-{now}", ["a"], {"work": "w"})
    cfg = json.load(open(repo.SERVE_CONFIG))
    assert cfg["clients"] == ["a"] and cfg["buffer"] == {"work": "w"} and cfg["tz"]
    d = repo.SESSIONS
    util.write_json(os.path.join(d, "a.1.json"), {"client": "a", "pid": os.getpid(), "state": "verbunden"})
    util.write_json(os.path.join(d, "a.2.json"), {"client": "a", "pid": 1, "state": "sichert", "bytes": 5})
    util.write_json(os.path.join(d, "b.3.json"), {"client": "b", "pid": 999999999, "state": "sichert"})
    util.write_json(os.path.join(d, "c.4.json"), {"pid": "x"})
    open(os.path.join(d, "kaputt.json"), "w").write("{")
    s = repo.sessions()
    assert s == {"a": {"state": "sichert", "reason": None, "mode": None, "bytes": 5, "since": None, "updated": None}}
    assert not os.path.exists(os.path.join(d, "b.3.json"))
    assert repo._tz_name()


def test_read_gate():
    g = repo._ReadGate()
    order = []
    import threading
    with g.read():
        t = threading.Thread(target=lambda: (g.exclusive().__enter__(), order.append("compact")))
        t.start()
        time.sleep(0.1)
        assert order == []
    t.join(5)
    assert order == ["compact"]


def test_short_error():
    from types import SimpleNamespace
    assert repo.short_error(SimpleNamespace(stdout="", stderr="")) == "unbekannter Fehler"
    assert repo.short_error(SimpleNamespace(stdout="a\n", stderr="Fehler X\nPID: 3\n")) == "Fehler X"


def test_borgro_reads_without_lock(borg_repo, tmp_path):
    from borgsrv import borgro
    borg_create("a-2026-01-01-00-00-00", make_source(tmp_path, {"f.txt": "hallo"}))
    os.makedirs(os.path.join(borg_repo, "lock.exclusive", "fremder@1"))   # ein Schreiber hält die Sperre
    r = util.run(util.borg_ro(["list", "--short", borg_repo]), env=util.borg_ro_env(), timeout=120)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["a-2026-01-01-00-00-00"]
    with pytest.raises(SystemExit):
        borgro.argv(["delete", "x"])
    with pytest.raises(SystemExit):
        borgro.argv([])
    assert borgro.argv(["extract", "r::a"]) == ["borg", "extract", "--bypass-lock", "r::a"]
    assert repo._count(borg_repo) == 1
    assert as_borg("true").returncode == 0
