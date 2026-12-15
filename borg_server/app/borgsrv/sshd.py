# SPDX-License-Identifier: GPL-3.0-or-later
"""sshd für borg serve starten, beaufsichtigen und stoppen.

Die privaten Host-Keys liegen im Tresor; sshd liest sie aus dem Arbeitsspeicher
(``vault.runtime_path``, siehe sshd_config). Die öffentlichen liegen in /data/ssh.
"""

import os
import shutil
import subprocess
import tempfile
import threading
import time

from . import util, vault
from .i18n import tr

KEY_DIR = os.path.join(util.DATA_DIR, "ssh")
ED25519 = os.path.join(KEY_DIR, "ssh_host_ed25519_key")
RSA = os.path.join(KEY_DIR, "ssh_host_rsa_key")
HOST_KEYS = (("ssh/ssh_host_ed25519_key", ["-t", "ed25519"]), ("ssh/ssh_host_rsa_key", ["-t", "rsa", "-b", "4096"]))


def ensure_host_keys():
    """Fehlende Host-Keys erzeugen (privat in den Tresor) und die öffentlichen Teile in /data/ssh ablegen."""
    os.makedirs(KEY_DIR, exist_ok=True)
    for rel, args in HOST_KEYS:
        pub = os.path.join(util.DATA_DIR, rel + ".pub")
        if vault.read(rel) is None:
            _generate(rel, args, pub)
        elif not os.path.exists(pub):
            r = util.run(["ssh-keygen", "-y", "-f", vault.runtime_path(rel)], check=True)
            _write_public(pub, r.stdout.encode())


def _generate(rel, args, pub):
    os.makedirs(vault.SECRETS_DIR, exist_ok=True)
    work = tempfile.mkdtemp(dir=vault.SECRETS_DIR)
    try:
        path = os.path.join(work, "key")
        util.run(["ssh-keygen", "-q", *args, "-N", "", "-f", path], check=True)
        with open(path, "rb") as f:
            vault.write(rel, f.read())
        with open(path + ".pub", "rb") as f:
            _write_public(pub, f.read())
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _write_public(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def host_key_pub():
    """Öffentlicher Ed25519-Host-Key (Typ und Schlüssel)."""
    with open(ED25519 + ".pub", encoding="utf-8") as f:
        return " ".join(f.read().split()[:2])


_fp = {}


def host_key_fingerprint():
    """Fingerabdruck des Host-Keys (je Key-Datei zwischengespeichert, ändert sich nur bei neuem Key)."""
    try:
        mtime = os.path.getmtime(ED25519 + ".pub")
    except OSError:
        return ""
    if _fp.get("mtime") != mtime:
        r = util.run(["ssh-keygen", "-l", "-f", ED25519 + ".pub"])
        parts = r.stdout.split()
        _fp.update(mtime=mtime, value=parts[1] if len(parts) > 1 else "")
    return _fp["value"]


class Sshd:
    def __init__(self):
        self.proc = None
        self.wanted = False
        self.lock = threading.Lock()
        self.thread = None

    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        with self.lock:
            if self.wanted:
                return
            r = util.run(["/usr/sbin/sshd", "-t"])
            if r.returncode != 0:
                raise RuntimeError(tr("sshd-Konfiguration ungültig: {error}", error=r.stderr.strip()))
            self.wanted = True
            self.thread = threading.Thread(target=self._loop, daemon=True, name="sshd")
            self.thread.start()

    def _loop(self):
        backoff = 1
        while self.wanted:
            started = time.time()
            self.proc = subprocess.Popen(["/usr/sbin/sshd", "-D", "-e"], stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True)
            util.log.info("sshd läuft (Container-Port 22).")
            for line in self.proc.stdout:
                util.log.info("sshd: " + line.rstrip())
            self.proc.wait()
            if not self.wanted:
                break
            util.log.warning(f"sshd beendet (Code {self.proc.returncode}), starte neu.")
            backoff = 1 if time.time() - started > 60 else min(backoff * 2, 60)
            time.sleep(backoff)

    def stop(self):
        with self.lock:
            self.wanted = False
            if self.running:
                self.proc.terminate()
                try:
                    self.proc.wait(10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            if self.thread:
                self.thread.join(15)
            self.proc = None
