# SPDX-License-Identifier: GPL-3.0-or-later
"""Gemeinsame Helfer: Pfade, Logging, Prozesse, JSON-Dateien."""

import datetime as dt
import json
import logging
import os
import subprocess
import tempfile

DATA_DIR = os.environ.get("DATA_DIR", "/data")
OPTIONS_FILE = os.environ.get("OPTIONS_FILE", os.path.join(DATA_DIR, "options.json"))
STATE_DIR = os.path.join(DATA_DIR, "state")
MOUNT_POINT = os.environ.get("MOUNT_POINT", "/backup-disk")
SCRIPTS = os.environ.get("SCRIPTS_DIR", "/opt/borg-server/scripts")
APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BORG_USER = "borg"
TEST_MODE = os.environ.get("BORG_SERVER_TEST") == "1"

log = logging.getLogger("borg")


def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def run(cmd, timeout=None, env=None, input=None, check=False):
    """Kommando ausführen, Ausgabe als Text sammeln."""
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=full_env,
        input=input,
        check=check,
    )


def borg_env(passphrase=None):
    env = {
        "BORG_BASE_DIR": os.path.join(MOUNT_POINT, ".borg-home"),
        "BORG_CACHE_DIR": os.path.join(MOUNT_POINT, ".borg-cache"),
        "BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK": "yes",
        "BORG_RELOCATED_REPO_ACCESS_IS_OK": "yes",
        "BORG_PASSPHRASE": passphrase or "",
        # Nie interaktiv nachfragen
        "BORG_DISPLAY_PASSPHRASE": "no",
    }
    return env


def borg(args, passphrase=None, timeout=None):
    """borg als Benutzer borg ausführen (Dateien auf der Platte gehören borg)."""
    return run(["su-exec", BORG_USER, "borg", *args], timeout=timeout, env=borg_env(passphrase))


def borg_ro(args):
    """Lesender borg-Befehl ohne Sperre über die schreibgeschützte Lesesicht (borgsrv.borgro)."""
    return ["su-exec", BORG_USER, "python3", "-m", "borgsrv.borgro", *args]


def borg_ro_env():
    return {**os.environ, **borg_env(), "PYTHONPATH": APP_DIR}


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, data, mode=0o600):
    """Atomar schreiben, damit ein Abbruch keine halbe Datei hinterlässt."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def now():
    return dt.datetime.now().astimezone()


def iso(ts):
    """Unix-Zeit oder datetime -> ISO-String mit Zeitzone (oder None)."""
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        ts = dt.datetime.fromtimestamp(ts).astimezone()
    return ts.isoformat(timespec="seconds")


def parse_time(s):
    """ISO-Zeit -> aware datetime; ohne Zone gilt Ortszeit (so liefert borg list)."""
    if not s:
        return None
    t = dt.datetime.fromisoformat(s) if isinstance(s, str) else s
    return t if t.tzinfo else t.astimezone()


def options():
    return read_json(OPTIONS_FILE, {})


def is_mounted():
    return os.path.ismount(MOUNT_POINT)
