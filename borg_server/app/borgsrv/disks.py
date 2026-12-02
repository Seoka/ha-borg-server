# SPDX-License-Identifier: GPL-3.0-or-later
"""Platten: Übersicht (nur lesend) und Aufrufe von disk.sh für Einhängen/Formatieren.

Die eigentlichen Lösch-/Formatier- und Einhänge-Schritte samt Schutzprüfungen
stehen in scripts/disk.sh und sind dort getestet.
"""

import json
import os
import re
import stat
import threading

from . import util

INSPECT_MNT = "/mnt/inspect"
_inspect_lock = threading.Lock()
TEST_LOOP = os.environ.get("BORG_SERVER_TEST_ALLOW_LOOP") == "1"


class DiskError(RuntimeError):
    pass


def _script(*args, timeout=None):
    r = util.run(["bash", os.path.join(util.SCRIPTS, "disk.sh"), *args], timeout=timeout)
    out = (r.stdout + r.stderr).strip()
    for line in out.splitlines():
        util.log.info(line.split("] ", 1)[-1] if line.startswith("[") else line)
    if r.returncode != 0:
        last = [line for line in out.splitlines() if line.strip()]
        msg = last[-1] if last else f"disk.sh {args[0]} fehlgeschlagen"
        raise DiskError(msg.split("FEHLER: ", 1)[-1].split("] ", 1)[-1])
    return out


def mount(disk_value):
    _script("mount", disk_value, "")


def umount():
    _script("umount")


def spindown(minutes, disk_value):
    if minutes:
        try:
            _script("spindown", str(minutes), disk_value)
        except DiskError as e:
            util.log.info(f"Spindown: {e}")


def format_disk(disk_value, unchecked, filesystem, label):
    confirm = "ERASE UNGEPRUEFT" if unchecked else "ERASE"
    # Markierung „schon formatiert“ gilt nur für den Konfigurations-Weg; hier
    # hat der Nutzer ausdrücklich bestätigt.
    marker = os.path.join(util.STATE_DIR, "formatted.json")
    if os.path.exists(marker):
        os.unlink(marker)
    _script("format", disk_value, confirm, filesystem, label, timeout=3600)


# Gerät auflösen ------------------------------------------------------------

def resolve(value):
    """Wert aus der Geräteauswahl (/dev/sdb oder /dev/disk/by-id/…) -> /dev/<name>."""
    if not value:
        return None
    if os.path.exists(value):
        return os.path.realpath(value)
    link = value[len("/dev/"):] if value.startswith("/dev/") else value
    try:
        for f in os.listdir("/run/udev/data"):
            if not f.startswith("b"):
                continue
            with open(os.path.join("/run/udev/data", f), encoding="utf-8", errors="replace") as fh:
                if f"S:{link}\n" in fh.read():
                    real = os.path.realpath(f"/sys/dev/block/{f[1:]}")
                    return "/dev/" + os.path.basename(real)
    except OSError:
        pass
    return None


def ensure_node(dev):
    if os.path.exists(dev):
        return True
    name = os.path.basename(dev)
    try:
        with open(f"/sys/class/block/{name}/dev", encoding="utf-8") as f:
            major, minor = (int(x) for x in f.read().strip().split(":"))
        os.mknod(dev, stat.S_IFBLK | 0o600, os.makedev(major, minor))
        return True
    except (OSError, ValueError):
        return False


def can_read(dev):
    ensure_node(dev)
    try:
        with open(dev, "rb") as f:
            f.read(4096)
        return True
    except OSError:
        return False


def blkid(dev, tag):
    r = util.run(["blkid", "-o", "value", "-s", tag, dev])
    return r.stdout.strip() if r.returncode == 0 else ""


def gpt_partitions(disk):
    """Partitionstabelle über die Platte selbst lesen (geht auch ohne Zugriff auf Partitionen)."""
    r = util.run(["sgdisk", "-p", disk])
    parts, started = [], False
    for line in r.stdout.splitlines():
        if line.startswith("Number"):
            started = True
            continue
        if started and line.strip():
            f = line.split(None, 6)
            if len(f) >= 6:
                parts.append({"number": f[0], "start": f[1], "end": f[2], "code": f[5], "name": f[6] if len(f) > 6 else ""})
    return parts


def lsblk(dev=None):
    cmd = ["lsblk", "-J", "-b", "-p", "-o", "NAME,TYPE,SIZE,TRAN,MODEL,SERIAL,PKNAME,LABEL,PARTLABEL,MOUNTPOINTS"]
    if dev:
        cmd.append(dev)
    r = util.run(cmd)
    try:
        return json.loads(r.stdout).get("blockdevices", [])
    except json.JSONDecodeError:
        return []


def is_system(disk, entry=None):
    texts = []
    if entry:
        for e in [entry] + entry.get("children", []):
            texts += [e.get("label") or "", e.get("partlabel") or ""]
    texts += [p["name"] for p in gpt_partitions(disk)]
    return any(t.startswith("hassos") for t in texts)


def _ro_opts(fs):
    return {"ext2": "ro,noload", "ext3": "ro,noload", "ext4": "ro,noload",
            "xfs": "ro,norecovery", "btrfs": "ro,rescue=nologreplay"}.get(fs, "ro")


def _usage(path):
    st = os.statvfs(path)
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize
    return {"total": total, "used": total - st.f_bfree * st.f_frsize, "free": free}


def _top(path, limit=30):
    try:
        names = sorted(os.listdir(path))
    except OSError:
        return [], 0
    out = []
    for n in names[:limit]:
        out.append(n + ("/" if os.path.isdir(os.path.join(path, n)) else ""))
    return out, len(names)


def inspect_fs(dev, fs, mounted_dev):
    """Belegung und oberste Einträge. Hängt NUR LESEND ein (ohne Journal-Replay)."""
    if mounted_dev and os.path.realpath(dev) == os.path.realpath(mounted_dev) and util.is_mounted():
        top, count = _top(util.MOUNT_POINT)
        return {**_usage(util.MOUNT_POINT), "top": top, "count": count, "in_use": True}
    if not fs:
        return None
    with _inspect_lock:
        os.makedirs(INSPECT_MNT, exist_ok=True)
        fstype = "ntfs3" if fs == "ntfs" else fs
        r = util.run(["mount", "-t", fstype, "-o", _ro_opts(fs), dev, INSPECT_MNT])
        if r.returncode != 0:
            return {"error": f"Dateisystem {fs} lässt sich hier nicht lesen"}
        try:
            top, count = _top(INSPECT_MNT)
            return {**_usage(INSPECT_MNT), "top": top, "count": count}
        finally:
            util.run(["umount", INSPECT_MNT])


def mounted_device():
    """Welches Gerät ist unter /backup-disk eingehängt?"""
    try:
        with open("/proc/self/mounts", encoding="utf-8") as f:
            for line in f:
                src, target = line.split()[:2]
                if target == util.MOUNT_POINT:
                    return src
    except OSError:
        pass
    return None


def overview(selected_value):
    """Alle Platten mit Inhalt, so weit lesbar. Systemplatte ohne Details."""
    selected = resolve(selected_value)
    mdev = mounted_device()
    disks = []
    for d in lsblk():
        typ = d.get("type")
        if not (typ == "disk" or (TEST_LOOP and typ == "loop")):
            continue
        if int(d.get("size") or 0) == 0 or "zram" in d["name"]:
            continue
        name = d["name"]
        readable = can_read(name)
        item = {
            "name": os.path.basename(name),
            "path": name,
            "model": (d.get("model") or "").strip(),
            "serial": (d.get("serial") or "").strip(),
            "size": int(d.get("size") or 0),
            "tran": d.get("tran") or "",
            "selected": name == selected,
            "readable": readable,
            "system": False,
            "fs": None,
            "partitions": [],
        }
        if readable:
            item["system"] = is_system(name, d)
        if item["system"]:
            disks.append(item)
            continue
        if readable:
            fs = blkid(name, "TYPE")
            if fs:
                item["fs"] = {"type": fs, "label": blkid(name, "LABEL"), "uuid": blkid(name, "UUID"),
                              "content": inspect_fs(name, fs, mdev)}
            gpt = {p["number"]: p for p in gpt_partitions(name)}
        else:
            gpt = {}
        for i, p in enumerate(c for c in d.get("children", []) if c.get("type") == "part"):
            pdev = p["name"]
            preadable = can_read(pdev)
            pfs = blkid(pdev, "TYPE") if preadable else ""
            m = re.search(r"(\d+)$", pdev)
            gp = gpt.get(m.group(1) if m else str(i + 1), {})
            item["partitions"].append({
                "name": os.path.basename(pdev),
                "size": int(p.get("size") or 0),
                "readable": preadable,
                "fs": pfs,
                "label": blkid(pdev, "LABEL") if preadable else "",
                "gpt_name": gp.get("name", ""),
                "content": inspect_fs(pdev, pfs, mdev) if preadable and pfs else None,
            })
        disks.append(item)
    disks.sort(key=lambda x: (not x["selected"], x["system"], x["name"]))
    return disks
