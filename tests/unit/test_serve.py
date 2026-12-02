# SPDX-License-Identifier: GPL-3.0-or-later
"""Wächter und Puffer mit echten borg-Clients (borg create/list/extract über borgsrv.serve)."""

import json
import os

import pytest
from borgsrv import buffer, naming, repo, transfer, util
from conftest import borg_client, make_source

MiB = 1024 * 1024
TPL = naming.DEFAULT_TEMPLATE


def setup_serve(buffer_size=None, extent=4 * MiB, clients=("seoka", "other")):
    cfg = None
    if buffer_size:
        b = buffer.Buffer(repo.WORK, buffer_size, extent)
        b.ensure()
        b.close()
        cfg = b.config()
    repo.write_serve_config(TPL, list(clients), cfg)
    return cfg


def names(client):
    r = borg_client(client, "list", "--short", "::")
    assert r.returncode == 0, r.stderr
    return r.stdout.split()


def repo_names():
    repo.invalidate()
    return [a["name"] for a in repo.archives(force=True, template=TPL, clients=["seoka", "other"])]


@pytest.fixture
def buffered(borg_repo, monkeypatch):
    monkeypatch.setattr(transfer, "EXTENT", 4 * MiB)
    return setup_serve(64 * MiB)


def test_direct_mode(borg_repo):
    setup_serve()
    src = make_source(None, {"a.txt": "eins"})
    r = borg_client("seoka", "create", "--stats", "::beliebig", src)
    assert r.returncode == 0, r.stderr
    (name,) = names("seoka")
    assert naming.owner(TPL, name) == "seoka"
    assert repo_names() == [name]
    assert names("other") == []                                       # sieht fremde Archive nicht
    r = borg_client("seoka", "extract", "--stdout", f"::{name}", src.lstrip("/") + "/a.txt")
    assert r.stdout == "eins"


def test_buffered_then_transferred(buffered):
    src = make_source(None, {"a.txt": "zwei", "b.bin": os.urandom(200000)})
    r = borg_client("seoka", "create", "--compression", "none", "::x", src)
    assert r.returncode == 0, r.stderr
    (name,) = names("seoka")
    assert repo_names() == []                                         # noch im Puffer
    st = transfer.status()
    assert st["clients"]["seoka"]["units"] == 1 and st["used"] > 0
    r = borg_client("seoka", "extract", "--stdout", f"::{name}", src.lstrip("/") + "/a.txt")
    assert r.stdout == "zwei"                                         # aus dem Puffer gelesen
    # zweites Backup: setzt auf dem gepufferten Stand auf
    r = borg_client("seoka", "create", "::y", src)
    assert r.returncode == 0, r.stderr
    assert len(names("seoka")) == 2
    changes = []
    transfer.run_once(lambda: changes.append(transfer.transferring()))
    assert changes[0] == "seoka" and changes[-1] is None
    assert sorted(repo_names()) == sorted(names("seoka"))
    assert transfer.status()["clients"] == {} and transfer.status()["used"] == 0
    assert transfer.drain(timeout=5) is True


def test_forbidden_operations(buffered):
    src = make_source(None, {"a": "1"})
    assert borg_client("seoka", "create", "::x", src).returncode == 0
    (name,) = names("seoka")
    for args, text in ((("delete", f"::{name}"), "nicht erlaubt"),
                       (("rename", f"::{name}", "neu"), "nicht erlaubt"),
                       (("check", "::"), "gesperrt"),
                       (("init", "-e", "none", "::"), "legt die App an"),
                       (("break-lock", "::"), "gesperrt")):
        r = borg_client("seoka", *args)
        assert r.returncode != 0 and text in r.stderr, (args, r.stderr)
    assert names("seoka") == [name]


def test_buffer_full_goes_direct(borg_repo, monkeypatch):
    setup_serve(16 * MiB, extent=4 * MiB)
    first = make_source(None, {"klein": "x"})
    assert borg_client("seoka", "create", "::a", first).returncode == 0       # liegt im Puffer
    big = make_source(None, {f"f{i}": os.urandom(3 * MiB) for i in range(8)})
    r = borg_client("seoka", "create", "--compression", "none", "--stats", "::b", big)
    assert r.returncode == 0, r.stderr
    assert len(repo_names()) == 2                                          # beide direkt im Repo
    assert buffer.Buffer.existing(repo.WORK).usage()["used"] == 0


def test_two_clients_counter_template(borg_repo, monkeypatch):
    global TPL
    tpl = "{clientname}-{counter:3}-{now:YYYY}"
    monkeypatch.setattr(__import__(__name__), "TPL", tpl)
    b = buffer.Buffer(repo.WORK, 64 * MiB, 4 * MiB)
    b.ensure()
    repo.write_serve_config(tpl, ["seoka", "other"], b.config())
    src = make_source(None, {"a": "1"})
    for c in ("seoka", "seoka", "other"):
        assert borg_client(c, "create", "::x", src).returncode == 0
    assert [n.split("-")[1] for n in names("seoka")] == ["001", "002"]
    assert [n.split("-")[1] for n in names("other")] == ["001"]


def test_merge_conflict(buffered):
    from borgsrv import manifest
    b = buffer.Buffer.existing(repo.WORK)
    u = buffer.ObjectUnit(b, "seoka-1", client="seoka", create=True)
    u.commit(adds={"seoka-2026": {"id": "00" * 32, "time": "2026-01-01T00:00:00.000000"}})
    u.close()
    os.system(f"chown -R borg {b.dir}")
    r = util.run(["su-exec", "borg", "python3", "-m", "borgsrv.merge", "--client", "seoka", "--config",
                  repo.SERVE_CONFIG], env={**util.borg_env(), "PYTHONPATH": util.APP_DIR})
    assert r.returncode == 0, r.stderr        # Archiv ohne Objekt: wird ins Manifest übernommen
    u = buffer.ObjectUnit(b, "seoka-2", client="seoka", create=True)
    u.commit(adds={"seoka-2026": {"id": "11" * 32, "time": "2026-01-01T00:00:00.000000"}})
    u.close()
    os.system(f"chown -R borg {b.dir}")
    r = util.run(["su-exec", "borg", "python3", "-m", "borgsrv.merge", "--client", "seoka", "--config",
                  repo.SERVE_CONFIG], env={**util.borg_env(), "PYTHONPATH": util.APP_DIR})
    assert r.returncode == 3 and "vergeben" in json.loads(r.stdout)["error"]
    assert manifest.later_stamp("2026-01-01T00:00:00.000000", "2999-01-01T00:00:00.000000") == "2999-01-01T00:00:00.000000"
    assert manifest.later_stamp("2999-01-01T00:00:00.000000") == "2999-01-01T00:00:00.000001"
    transfer._last_error.clear()
    transfer.run_once(lambda: None)
    assert "vergeben" in transfer.status()["errors"]["seoka"] or transfer.status()["errors"]["seoka"]
