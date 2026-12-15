# SPDX-License-Identifier: GPL-3.0-or-later
"""Gemeinsame Umgebung der Unit-Tests.

Läuft im Client-Image als root (wie die App) mit echtem borg. Alle Pfade der App
zeigen in ein temporäres Verzeichnis; die Umgebung muss stehen, bevor borgsrv
importiert wird, weil die Module ihre Pfade beim Import festlegen.
"""

import os
import pwd
import shutil
import subprocess
import sys
import tempfile

import pytest

BASE = tempfile.mkdtemp(prefix="borgsrv-unit-")
os.chmod(BASE, 0o755)
ENV = {
    "DATA_DIR": os.path.join(BASE, "data"),
    "MOUNT_POINT": os.path.join(BASE, "disk"),
    "SCRIPTS_DIR": os.path.join(os.path.dirname(__file__), "..", "..", "borg_server", "scripts"),
    "BORGSRV_SERVE_CONFIG": os.path.join(BASE, "etc", "serve.json"),
    "BORGSRV_SESSIONS": os.path.join(BASE, "run", "sessions"),
    "AUTH_FILE": os.path.join(BASE, "etc", "authorized_keys", "borg"),
    "SECRETS_DIR": os.path.join(BASE, "shm", "borgsrv"),
    "VAULT_KDF_MEMORY": str(1024 * 1024),
    "VAULT_KDF_ITERATIONS": "1",
    "BORG_SERVER_TEST": "1",
    "TZ": "Europe/Berlin",
}
os.environ.update(ENV)
for d in ("data", "disk", "etc", "run", "shm"):
    os.makedirs(os.path.join(BASE, d), exist_ok=True)
BORG = pwd.getpwnam("borg")
os.chown(os.path.join(BASE, "disk"), BORG.pw_uid, BORG.pw_gid)

from borgsrv import repo, store, util, vault  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
KEYS = os.path.join(BASE, "keys")


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(BASE, ignore_errors=True)


@pytest.fixture
def base():
    return BASE


def reset_vault():
    """Tresor im Speicher vergessen (wie nach einem Neustart der App)."""
    vault._state.update(status=vault.LOCKED, secrets=None, db=None, on_change=None)
    vault._opened.clear()


@pytest.fixture(autouse=True)
def _open_vault_like_the_app():
    reset_vault()
    vault.on_change(store.mirror)
    vault.prepare()
    yield
    reset_vault()


@pytest.fixture(autouse=True)
def _empty_disk_data_and_caches_after_each_test(monkeypatch):
    yield
    for d in ("data", "etc", "run", "src", "clients", "shm"):
        p = os.path.join(BASE, d)
        shutil.rmtree(p, ignore_errors=True)
        os.makedirs(p, exist_ok=True)
    disk = os.path.join(BASE, "disk")
    for f in os.listdir(disk):
        p = os.path.join(disk, f)
        shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)
    repo.invalidate()


@pytest.fixture
def mounted(monkeypatch):
    """Platte gilt als eingehängt (das Verzeichnis ist kein echter Mountpoint)."""
    monkeypatch.setattr(util, "is_mounted", lambda: True)
    return util.MOUNT_POINT


@pytest.fixture
def borg_repo(mounted):
    """Leeres gemeinsames Repo wie nach dem ersten Start der App."""
    repo.ensure("{clientname}-{now:YYYY-MM-DD-HH-mm-ss}", [])
    return repo.REPO


def as_borg(*cmd, **kw):
    return subprocess.run(["su-exec", "borg", *cmd], capture_output=True, text=True, **kw)


def make_source(files):
    """Quellordner für borg create; liegt außerhalb von tmp_path, weil borg dort (0700) nicht lesen darf."""
    import pathlib
    import uuid
    src = pathlib.Path(BASE) / "src" / uuid.uuid4().hex
    src.mkdir(parents=True)
    for name, data in files.items():
        p = src / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
    subprocess.run(["chmod", "-R", "a+rX", os.path.join(BASE, "src")], check=True)
    return str(src)


def borg_create(name, src, timestamp=None, comment=None):
    """Archiv direkt (ohne Wächter) im Repo anlegen, wie es die App selbst tut."""
    args = ["create", "--compression", "none"]
    if timestamp:
        args += ["--timestamp", timestamp]
    if comment:
        args += ["--comment", comment]
    r = util.borg([*args, f"{repo.REPO}::{name}", src], timeout=300)
    assert r.returncode == 0, r.stderr
    repo.invalidate()


def _new_ssh_key():
    os.makedirs(KEYS, exist_ok=True)
    path = tempfile.mktemp(dir=KEYS)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", path], check=True)
    with open(path + ".pub") as f:
        return f.read().strip()


@pytest.fixture
def ssh_key():
    """Gültiger ed25519-Public-Key (je Test neu)."""
    return _new_ssh_key()


@pytest.fixture
def other_ssh_key():
    """Ein zweiter, anderer ed25519-Public-Key (z. B. für ein neues Gerät)."""
    return _new_ssh_key()


sys.path.insert(0, HERE)


def borg_client(client, *args, input=None, timeout=300, extra_env=None):
    """``borg ARGS`` als Client ``client`` über den Wächter, ohne SSH: BORG_RSH startet borgsrv.serve direkt.

    Das Repo heißt ``::`` bzw. ssh://x/borg.
    """
    home = os.path.join(BASE, "clients", client)
    os.makedirs(home, exist_ok=True)
    os.chown(os.path.join(BASE, "clients"), BORG.pw_uid, BORG.pw_gid)
    os.chown(home, BORG.pw_uid, BORG.pw_gid)
    rsh = os.path.join(home, "rsh.sh")
    with open(rsh, "w") as f:
        f.write(f"#!/bin/sh\nexec env PYTHONPATH={util.APP_DIR} python3 -m borgsrv.serve --client {client} "
                f"--config {repo.SERVE_CONFIG}\n")
    os.chmod(rsh, 0o755)
    env = {**os.environ, "BORG_RSH": rsh, "BORG_REPO": "ssh://borg@x/borg", "BORG_BASE_DIR": home,
           "BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK": "yes", "BORG_RELOCATED_REPO_ACCESS_IS_OK": "yes",
           **(extra_env or {})}
    return subprocess.run(["su-exec", "borg", "borg", *args], capture_output=True, text=True, env=env,
                          input=input, timeout=timeout)
