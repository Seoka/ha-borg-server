# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
from types import SimpleNamespace

import pytest
from borgsrv import disks, util


def R(stdout="", rc=0, stderr=""):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=rc)


def test_script_ok_and_error(monkeypatch):
    calls = []

    def run(cmd, timeout=None):
        calls.append(cmd)
        if cmd[2] == "umount":
            return R("[2026] FEHLER: Platte belegt\n", 1)
        return R("[2026-01-01] eingehängt\nzweite Zeile\n")
    monkeypatch.setattr(disks.util, "run", run)
    disks.mount("/dev/sdx")
    assert calls[0][1].endswith("disk.sh") and calls[0][2:] == ["mount", "/dev/sdx", ""]
    with pytest.raises(disks.DiskError, match="^Platte belegt$"):
        disks.umount()
    disks.spindown(0, "/dev/sdx")
    disks.spindown(10, "/dev/sdx")
    assert calls[-1][2:] == ["spindown", "10", "/dev/sdx"]
    monkeypatch.setattr(disks.util, "run", lambda cmd, timeout=None: R("", 1))
    with pytest.raises(disks.DiskError, match="spindown fehlgeschlagen"):
        disks._script("spindown")
    disks.spindown(5, "/dev/x")       # Fehler nur geloggt


def test_format_removes_marker(monkeypatch):
    os.makedirs(util.STATE_DIR, exist_ok=True)
    marker = os.path.join(util.STATE_DIR, "formatted.json")
    open(marker, "w").close()
    seen = []
    monkeypatch.setattr(disks, "_script", lambda *a, timeout=None: seen.append(a))
    disks.format_disk("/dev/sdx", True, "xfs", "lbl")
    assert not os.path.exists(marker)
    assert seen == [("format", "/dev/sdx", "ERASE UNGEPRUEFT", "xfs", "lbl")]
    disks.format_disk("/dev/sdx", False, "ext4", "lbl")
    assert seen[-1][2] == "ERASE"


def test_resolve(tmp_path, monkeypatch):
    assert disks.resolve("") is None
    f = tmp_path / "dev"
    f.write_text("")
    assert disks.resolve(str(f)) == str(f)
    udev = tmp_path / "udev"
    udev.mkdir()
    (udev / "b8:16").write_text("S:disk/by-id/ata-X\nE:x\n")
    (udev / "c1:1").write_text("S:disk/by-id/ata-X\n")
    real_listdir, real_open, real_realpath = os.listdir, open, os.path.realpath
    monkeypatch.setattr(disks.os, "listdir", lambda p: real_listdir(udev) if p == "/run/udev/data" else real_listdir(p))
    monkeypatch.setattr("builtins.open", lambda p, *a, **kw: real_open(str(udev / os.path.basename(p)), *a, **kw)
                        if str(p).startswith("/run/udev/data") else real_open(p, *a, **kw))
    monkeypatch.setattr(disks.os.path, "realpath", lambda p: "/sys/devices/x/block/sdb" if p == "/sys/dev/block/8:16"
                        else real_realpath(p))
    assert disks.resolve("/dev/disk/by-id/ata-X") == "/dev/sdb"
    assert disks.resolve("disk/by-id/fehlt") is None


def test_resolve_without_udev(monkeypatch):
    real = os.listdir

    def boom(p):
        if p == "/run/udev/data":
            raise OSError("nope")
        return real(p)
    monkeypatch.setattr(disks.os, "listdir", boom)
    assert disks.resolve("/dev/gibtsnicht") is None


def test_nodes_and_read(tmp_path):
    assert disks.ensure_node("/dev/null") is True
    assert disks.ensure_node(str(tmp_path / "sdzz")) is False
    assert disks.can_read("/dev/zero") is True
    assert disks.can_read(str(tmp_path / "fehlt")) is False


GPT = """Disk /dev/sdb: 9767541168 sectors, 4.5 TiB
Number  Start (sector)    End (sector)  Size       Code  Name
   1            2048      9767541134   4.5 TiB     8300  borgbackup
   2            2048           4096   1 MiB       EF02
"""


def test_tools(monkeypatch):
    out = {"blkid": R("ext4\n"), "sgdisk": R(GPT),
           "lsblk": R(json.dumps({"blockdevices": [{"name": "/dev/sdb"}]}))}
    monkeypatch.setattr(disks.util, "run", lambda cmd, **kw: out[cmd[0]])
    assert disks.blkid("/dev/sdb", "TYPE") == "ext4"
    parts = disks.gpt_partitions("/dev/sdb")
    assert parts[0] == {"number": "1", "start": "2048", "end": "9767541134", "code": "8300", "name": "borgbackup"}
    assert parts[1]["name"] == ""
    assert disks.lsblk("/dev/sdb") == [{"name": "/dev/sdb"}]
    out["lsblk"] = R("kaputt")
    out["blkid"] = R("", 2)
    assert disks.lsblk() == [] and disks.blkid("/dev/sdb", "TYPE") == ""
    out["sgdisk"] = R("Number\n 1 0 1 1 MiB 8300 hassos-boot\n")
    assert disks.is_system("/dev/sda", {"label": "", "children": [{"partlabel": "x"}]})
    assert disks.is_system("/dev/sda") is True
    out["sgdisk"] = R("")
    assert not disks.is_system("/dev/sdb", {"label": "data"})
    assert disks._ro_opts("xfs") == "ro,norecovery" and disks._ro_opts("vfat") == "ro"


def test_inspect_and_mounted_device(monkeypatch, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b.txt").write_text("x")
    assert disks._top(str(tmp_path)) == (["a/", "b.txt"], 2)
    assert disks._top(str(tmp_path / "fehlt")) == ([], 0)
    assert disks._usage(str(tmp_path))["total"] > 0
    monkeypatch.setattr(disks.util, "is_mounted", lambda: True)
    monkeypatch.setattr(disks.util, "MOUNT_POINT", str(tmp_path))
    assert disks.inspect_fs("/dev/null", "ext4", "/dev/null")["in_use"] is True
    assert disks.inspect_fs("/dev/sdq", None, None) is None
    monkeypatch.setattr(disks, "INSPECT_MNT", str(tmp_path / "insp"))
    calls = []
    monkeypatch.setattr(disks.util, "run", lambda cmd, **kw: calls.append(cmd) or R(rc=0 if cmd[0] == "umount" else 32))
    assert "lässt sich" in disks.inspect_fs("/dev/sdq1", "ntfs", None)["error"]
    assert calls[0][:3] == ["mount", "-t", "ntfs3"]
    monkeypatch.setattr(disks.util, "run", lambda cmd, **kw: calls.append(cmd) or R())
    r = disks.inspect_fs("/dev/sdq1", "ext4", None)
    assert r["count"] == 0 and calls[-1][0] == "umount"
    assert disks.mounted_device() in (None,) or isinstance(disks.mounted_device(), str)
    monkeypatch.setattr(disks.util, "MOUNT_POINT", "/")
    assert disks.mounted_device()


def test_overview(monkeypatch):
    devs = [
        {"name": "/dev/sda", "type": "disk", "size": 100, "children": [{"label": "hassos-data", "name": "/dev/sda1"}]},
        {"name": "/dev/sdb", "type": "disk", "size": 5000, "model": " ST5000 ", "serial": "W1", "tran": "usb",
         "children": [{"name": "/dev/sdb1", "type": "part", "size": 4999}, {"name": "/dev/sdb2", "type": "part"},
                      {"name": "/dev/sdbx", "type": "part"}]},
        {"name": "/dev/sdc", "type": "disk", "size": 0},
        {"name": "/dev/zram0", "type": "disk", "size": 5},
        {"name": "/dev/loop0", "type": "loop", "size": 5},
        {"name": "/dev/sdd", "type": "disk", "size": 7},
        {"name": "/dev/sde", "type": "disk", "size": 8},
    ]
    monkeypatch.setattr(disks, "lsblk", lambda dev=None: devs)
    monkeypatch.setattr(disks, "resolve", lambda v: "/dev/sdb")
    monkeypatch.setattr(disks, "mounted_device", lambda: "/dev/sdb1")
    monkeypatch.setattr(disks, "can_read", lambda d: d not in ("/dev/sdd", "/dev/sdb2"))
    monkeypatch.setattr(disks, "gpt_partitions", lambda d: [{"number": "1", "name": "borg"}] if d == "/dev/sdb" else [])
    monkeypatch.setattr(disks, "blkid", lambda d, tag: {"/dev/sdb1": "ext4", "/dev/sde": "xfs"}.get(d, "") if tag == "TYPE" else "lbl")
    monkeypatch.setattr(disks, "inspect_fs", lambda d, fs, m: {"dev": d, "fs": fs})
    out = disks.overview("/dev/disk/by-id/x")
    assert [d["name"] for d in out] == ["sdb", "sdd", "sde", "sda"]
    sdb = out[0]
    assert sdb["selected"] and sdb["model"] == "ST5000" and sdb["fs"] is None
    assert sdb["partitions"][0] == {"name": "sdb1", "size": 4999, "readable": True, "fs": "ext4", "label": "lbl",
                                    "gpt_name": "borg", "content": {"dev": "/dev/sdb1", "fs": "ext4"}}
    assert sdb["partitions"][1]["readable"] is False and sdb["partitions"][1]["content"] is None
    assert out[1]["readable"] is False
    assert out[2]["fs"]["type"] == "xfs"
    assert out[3]["system"] is True
    monkeypatch.setattr(disks, "TEST_LOOP", True)
    assert "loop0" in [d["name"] for d in disks.overview("")]
