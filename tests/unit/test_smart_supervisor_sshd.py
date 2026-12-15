# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from borgsrv import smart, sshd, supervisor, util, vault


def _smartctl(monkeypatch, outputs):
    calls = []

    def run(cmd, timeout=None, **kw):
        calls.append(cmd)
        return SimpleNamespace(stdout=outputs.pop(0) if outputs else "", returncode=0)
    monkeypatch.setattr(smart.util, "run", run)
    return calls


def test_smart(monkeypatch):
    monkeypatch.setattr(smart, "_last", {"state": "unbekannt"})
    assert smart.read(None) == {"state": "unbekannt"}
    ok = {"smart_status": {"passed": True}, "temperature": {"current": 31}, "power_on_time": {"hours": 9},
          "model_name": "ST5000", "ata_smart_attributes": {"table": [{"id": 5, "raw": {"value": 0}}]}}
    calls = _smartctl(monkeypatch, ["kein json", json.dumps(ok)])
    r = smart.read("/dev/sdx")
    assert r["state"] == "OK" and r["temperature"] == 31 and r["model"] == "ST5000"
    assert calls[1][-3:] == ["-d", "sat", "/dev/sdx"]
    warn = dict(ok, ata_smart_attributes={"table": [{"id": 197, "raw": {"value": 3}}]})
    _smartctl(monkeypatch, [json.dumps(warn)])
    assert smart.read("/dev/sdx")["state"] == "Warnung"
    _smartctl(monkeypatch, [json.dumps(dict(ok, smart_status={"passed": False}))])
    assert smart.read("/dev/sdx")["state"] == "FEHLER"
    asleep = {"smartctl": {"messages": [{"string": "Device is in STANDBY mode, exit(2)"}]}}
    _smartctl(monkeypatch, [json.dumps(asleep)])
    r = smart.read("/dev/sdx")
    assert r["sleeping"] is True and r["state"] == "FEHLER"
    monkeypatch.setattr(smart, "_last", {"state": "unbekannt"})
    _smartctl(monkeypatch, ["{}", "{}"])
    assert smart.read("/dev/sdx") == {"state": "nicht verfügbar"}


class _Sup(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        assert self.headers["Authorization"] == "Bearer tok"
        data = {
            "/addons/self/info": {"network": {"22/tcp": 2345}, "hostname": "abc-borg",
                                  "options": {"maintenance_time": "05:00", "label": "borgbackup"}},
            "/network/info": {"interfaces": [
                {"primary": False, "ipv4": {"address": ["10.0.0.2/24"]}},
                {"primary": True, "ipv4": {"address": ["192.168.1.5/24"]}},
                {"primary": False, "ipv4": None}]},
            "/services/mqtt": {"host": "core-mosquitto", "port": 1883},
        }.get(self.path)
        if data is None:
            self.send_response(500)
            self.end_headers()
            return
        body = json.dumps({"result": "ok", "data": data}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.read(n))
        POSTED.append((self.path, self.headers["Authorization"], body))
        if self.path.endswith("/kaputt"):
            self.send_response(500)
            self.end_headers()
            return
        out = json.dumps({"data": {"echo": body}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


POSTED = []


@pytest.fixture
def sup(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Sup)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(supervisor, "BASE", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setenv("SUPERVISOR_TOKEN", "tok")
    yield
    srv.shutdown()


def test_supervisor(sup, monkeypatch):
    assert supervisor.ssh_port() == 2345
    assert supervisor.host_addresses() == ["192.168.1.5", "10.0.0.2"]
    assert supervisor.api("/discovery", method="POST", body={"a": 1}) == {"echo": {"a": 1}}
    assert supervisor.api("/kaputt") is None
    assert supervisor.stored_options() == {"maintenance_time": "05:00", "label": "borgbackup"}
    assert supervisor.replace_options({"maintenance_time": "05:00"}) is True
    assert supervisor.mqtt()["host"] == "core-mosquitto"
    assert supervisor.fire_event("borg_server_test", {"phase": "beginnt"}) is True
    assert POSTED[-1] == ("/core/api/events/borg_server_test", "Bearer tok", {"phase": "beginnt"})
    assert supervisor.fire_event("kaputt", {}) is False
    monkeypatch.setenv("MQTT_HOST", "mq")
    monkeypatch.setenv("MQTT_USER", "u")
    assert supervisor.mqtt() == {"host": "mq", "port": 1883, "username": "u", "password": "", "ssl": False}


def test_supervisor_without_token(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    assert supervisor.api("/x") is None
    assert supervisor.fire_event("borg_server_test", {}) is False
    monkeypatch.setenv("SSH_PORT", "2223")
    assert supervisor.ssh_port() == 2223
    assert supervisor.host_addresses() == []


def test_host_keys(monkeypatch):
    monkeypatch.setattr(sshd, "_fp", {})
    assert sshd.host_key_fingerprint() == ""
    sshd.ensure_host_keys()
    first_key = sshd.host_key_pub()
    sshd.ensure_host_keys()
    assert sshd.host_key_pub() == first_key, "vorhandene Host-Keys bleiben"
    assert sshd.host_key_pub().startswith("ssh-ed25519 ")
    fp = sshd.host_key_fingerprint()
    assert fp.startswith("SHA256:") and sshd.host_key_fingerprint() == fp
    private = vault.runtime_path("ssh/ssh_host_ed25519_key")
    assert vault.read("ssh/ssh_host_ed25519_key").startswith(b"-----BEGIN OPENSSH PRIVATE KEY")
    assert stat.S_IMODE(os.stat(private).st_mode) == 0o600
    assert not os.path.exists(sshd.ED25519), "kein privater Key in /data"
    assert not [f for f in os.listdir(vault.SECRETS_DIR) if f.startswith("tmp")], "Arbeitsordner aufgeräumt"


def test_missing_public_key_is_derived_from_the_vault(monkeypatch):
    monkeypatch.setattr(sshd, "_fp", {})
    sshd.ensure_host_keys()
    first_key = sshd.host_key_pub()
    os.unlink(sshd.ED25519 + ".pub")
    sshd.ensure_host_keys()
    assert sshd.host_key_pub() == first_key


def test_sshd_supervises_and_restarts(monkeypatch):
    starts = []
    real_popen = subprocess.Popen

    def popen(cmd, **kw):
        starts.append(cmd)
        return real_popen(["sh", "-c", "echo hallo; exit 3" if len(starts) == 1 else "echo läuft; sleep 30"],
                                **kw)
    monkeypatch.setattr(sshd.subprocess, "Popen", popen)
    monkeypatch.setattr(sshd.util, "run", lambda cmd, **kw: SimpleNamespace(returncode=0, stderr=""))
    monkeypatch.setattr(sshd.time, "sleep", lambda s: None)
    s = sshd.Sshd()
    s.start()
    s.start()
    for _ in range(100):
        if len(starts) >= 2 and s.running:
            break
        threading.Event().wait(0.05)
    assert s.running and len(starts) == 2
    s.stop()
    assert not s.running


def test_sshd_bad_config(monkeypatch):
    monkeypatch.setattr(sshd.util, "run", lambda cmd, **kw: SimpleNamespace(returncode=1, stderr="kaputt"))
    with pytest.raises(RuntimeError, match="kaputt"):
        sshd.Sshd().start()


def test_sshd_kill_on_hang(monkeypatch):
    s = sshd.Sshd()
    proc = subprocess.Popen(["sh", "-c", "trap '' TERM; sleep 30"])
    s.proc = proc
    waits = []
    real_wait = proc.wait

    def wait(timeout=None):
        if timeout and not waits:
            waits.append(timeout)
            raise subprocess.TimeoutExpired("sh", timeout)
        return real_wait()
    proc.wait = wait
    s.stop()
    assert waits == [10] and real_wait(5) is not None
    assert os.path.exists("/proc") and util.TEST_MODE
