# SPDX-License-Identifier: GPL-3.0-or-later
import datetime as dt
import json
import os

import pytest
from borgsrv import util


def test_json_roundtrip(tmp_path):
    p = tmp_path / "a" / "b.json"
    util.write_json(str(p), {"ä": 1})
    assert util.read_json(str(p), None) == {"ä": 1}
    assert oct(os.stat(p).st_mode & 0o777) == "0o600"
    assert util.read_json(str(tmp_path / "fehlt.json"), "x") == "x"
    (tmp_path / "kaputt.json").write_text("{")
    assert util.read_json(str(tmp_path / "kaputt.json"), []) == []


def test_write_json_leaves_no_temp_on_error(tmp_path):
    with pytest.raises(TypeError):
        util.write_json(str(tmp_path / "x.json"), {"a": object()})
    assert os.listdir(tmp_path) == []


def test_times():
    assert util.iso(None) is None
    assert util.iso(0).startswith("1970-01-01")
    t = util.now()
    assert util.iso(t) == t.isoformat(timespec="seconds")
    assert util.parse_time(None) is None
    assert util.parse_time("2026-01-01T00:00:00").tzinfo is not None
    aware = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
    assert util.parse_time(aware) is aware


def test_run_and_env():
    r = util.run(["sh", "-c", "echo $X; cat"], env={"X": "1"}, input="in")
    assert r.stdout == "1\nin"
    env = util.borg_env("geheim")
    assert env["BORG_PASSPHRASE"] == "geheim"
    assert env["BORG_BASE_DIR"].startswith(util.MOUNT_POINT)
    assert util.borg_ro(["list", "x"])[2:] == ["python3", "-m", "borgsrv.borgro", "list", "x"]
    assert util.borg_ro_env()["PYTHONPATH"] == util.APP_DIR


def test_options_and_logging(tmp_path, monkeypatch):
    monkeypatch.setattr(util, "OPTIONS_FILE", str(tmp_path / "o.json"))
    assert util.options() == {}
    (tmp_path / "o.json").write_text(json.dumps({"disk": "/dev/x"}))
    assert util.options()["disk"] == "/dev/x"
    util.setup_logging()
    assert util.is_mounted() in (True, False)
    assert util.borg(["--version"]).stdout.startswith("borg 1.4")
