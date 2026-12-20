# SPDX-License-Identifier: GPL-3.0-or-later
"""Hauptprogramm, Oberfläche (JSON-API über HTTP) und Downloads gegen ein echtes Repo."""

import http.client
import io
import json
import logging
import os
import shutil
import tarfile
import threading
import time
import zipfile
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from borgsrv import (
    disks,
    downloads,
    main,
    mqttbrokers,
    repo,
    transfer,
    util,
    web,
)
from borgsrv.sources import ssh
from borgsrv.sources.fritzbox import fritzmail
from borgsrv.sources.homeassistant import haagent, haapi
from borgsrv.sources.shelly import shelly, shellybackup
from borgsrv.sources.syncthing import syncthing
from conftest import borg_create, make_source
from fakeshelly import FakeShelly

MiB = 1024 * 1024


@pytest.fixture
def app(borg_repo, monkeypatch, tmp_path):
    util.write_json(util.OPTIONS_FILE, {"disk": "/dev/test", "maintenance_time": "04:30"})
    monkeypatch.setattr(main.sshd.Sshd, "start", lambda self: setattr(self, "wanted", True))
    monkeypatch.setattr(main.sshd.Sshd, "stop", lambda self: setattr(self, "wanted", False))
    monkeypatch.setattr(main.sshd.Sshd, "running", property(lambda self: self.wanted))
    monkeypatch.setattr(disks, "mount", lambda v: None)
    monkeypatch.setattr(disks, "umount", lambda: None)
    monkeypatch.setattr(disks, "resolve", lambda v: "/dev/sdz" if v else None)
    monkeypatch.setattr(web.supervisor, "host_addresses", lambda: ["192.168.1.5"])
    monkeypatch.setattr(web.supervisor, "ssh_port", lambda: 2222)
    monkeypatch.setattr(web.supervisor, "self_info", lambda: {"hostname": "abc-borg"})
    main.sshd.ensure_host_keys()
    monkeypatch.setattr(transfer, "TEST_SIZE", 32 * MiB)
    monkeypatch.setattr(transfer, "EXTENT", 4 * MiB)
    a = main.App()
    assert a.mount()
    a.prepare_repo()
    a.apply_clients()
    haagent.configure(a.template, a.refresh_status, a.client_names)
    web.Handler.app = a
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    a.port = srv.server_address[1]
    yield a
    srv.shutdown()
    srv.server_close()


def api(a, method, path, body=None, header=True, raw=False):
    c = http.client.HTTPConnection("127.0.0.1", a.port, timeout=120)
    h = {"Content-Type": "application/json"}
    if header:
        h["X-Requested-With"] = "borg-ui"
    c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, (data if raw else json.loads(data) if data else None), r


def wait_job(a, jid):
    for _ in range(600):
        j = a.jobs.get(jid)
        if j.state != "läuft":
            return j
        time.sleep(0.1)
    raise AssertionError("Job hängt")


def test_ui_clients_settings_state(app, ssh_key):
    st, page, r = api(app, "GET", "/", raw=True)
    assert st == 200 and b"<html" in page.lower() and "text/html" in r.getheader("Content-Type")
    assert api(app, "GET", "/app.js", raw=True)[0] == 200
    assert api(app, "GET", "/fehlt.js")[0] == 404
    assert api(app, "GET", "/../etc/passwd")[0] == 404
    assert api(app, "POST", "/x")[0] == 405
    assert api(app, "POST", "/api/clients", {}, header=False)[0] == 403
    assert api(app, "POST", "/api/clients", {"name": "Gross"})[0] == 400
    st, c, _ = api(app, "POST", "/api/clients", {"name": "seoka", "public_key": ssh_key})
    assert st == 200 and c["setup"]["repo"] == "ssh://borg@192.168.1.5:2222/borg"
    assert "seoka-" in c["setup"]["example_name"]
    assert "--client seoka" in open(ssh.AUTH_FILE).read()
    assert api(app, "GET", "/api/clients/seoka")[1]["name"] == "seoka"
    assert api(app, "POST", "/api/clients/seoka", {"overdue_hours": 3})[1]["overdue_hours"] == 3
    assert api(app, "GET", "/api/clients/fehlt")[0] == 404
    st, state, _ = api(app, "GET", "/api/state")
    assert st == 200 and [c["name"] for c in state["clients"]] == ["homeassistant", "seoka"] and state["server"]["mounted"] is True
    assert state["server"]["buffer"]["size"] == 32 * MiB and state["maintenance_time"] == "04:30"
    assert state["overview_layout"] == {"groups": None, "assign": {}, "order": [], "collapsed": []}
    st, layout, _ = api(app, "POST", "/api/overview-layout", {"order": ["seoka", "homeassistant"], "collapsed": ["art-ssh"]})
    assert st == 200 and layout["order"] == ["seoka", "homeassistant"] and layout["collapsed"] == ["art-ssh"]
    assert api(app, "GET", "/api/state")[1]["overview_layout"] == layout
    assert api(app, "POST", "/api/overview-layout", {"groups": "ssh"})[0] == 400
    assert api(app, "GET", "/api/template-help")[1]["tokens"]
    assert api(app, "GET", "/api/template-preview?t=%7Bclientname%7D-%7Bnow%3AYYYY%7D")[1]["error"] is None
    assert api(app, "GET", "/api/template-preview?t=x")[1]["example"] is None
    assert api(app, "GET", "/api/ha-agent")[1]["host"] == "abc-borg"
    assert api(app, "POST", "/api/refresh", {})[1] == {"ok": True}
    assert api(app, "GET", "/api/settings")[1]["detected_hosts"] == ["192.168.1.5"]
    assert api(app, "POST", "/api/settings", {"buffer_gib": 3})[1]["buffer_gib"] == 3
    st, _, _ = api(app, "POST", "/api/settings", {"archive_template": "{clientname}_{now:YYYY-MM-DD-HH-mm-ss}"})
    assert st == 200
    rename = next(j for j in app.jobs.all() if j.kind == "rename")
    assert wait_job(app, rename.id).state == "ok"
    assert api(app, "POST", "/api/run", {"action": "nix"})[0] == 400
    assert api(app, "POST", "/api/run", {"action": "check", "name": "fehlt"})[0] == 404
    assert api(app, "GET", "/api/nix")[0] == 404
    c2 = http.client.HTTPConnection("127.0.0.1", app.port)
    c2.request("POST", "/api/refresh", body="{kaputt", headers={"X-Requested-With": "borg-ui",
                                                                "Content-Length": "7"})
    assert c2.getresponse().status == 400
    c2.close()
    c3 = http.client.HTTPConnection("127.0.0.1", app.port)
    c3.request("POST", "/api/refresh", body="x" * 70000, headers={"X-Requested-With": "borg-ui"})
    assert c3.getresponse().status == 413
    c3.close()
    assert api(app, "DELETE", "/api/clients/seoka")[1] == {"ok": True}
    assert open(ssh.AUTH_FILE).read() == ""


def _check_downloads(app):
    st, d, _ = api(app, "POST", "/api/downloads", {"archive": "seoka-2026-01-01-10-00-00", "format": "tar.gz"})
    assert st == 200 and d["state"] == "bereit"
    st, data, _ = api(app, "GET", f"/api/downloads/{d['token']}/file", raw=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        assert any(n.endswith("a.txt") for n in t.getnames())
    st, d, _ = api(app, "POST", "/api/downloads", {"archive": "seoka-2026-01-01-10-00-00", "format": "zip",
                                                   "password": "geheim"})
    assert st == 200 and d["state"] == "läuft"
    for _ in range(300):
        v = api(app, "GET", f"/api/downloads/{d['token']}")[1]
        if v["state"] != "läuft":
            break
        time.sleep(0.1)
    assert v["state"] == "bereit", v
    st, data, _ = api(app, "GET", f"/api/downloads/{d['token']}/file", raw=True)
    assert zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert api(app, "GET", "/api/downloads/AAAAAAAAAAAAAAAA")[0] == 404
    assert api(app, "GET", "/api/downloads/AAAAAAAAAAAAAAAA/file")[0] == 404
    for bad in ({"archive": "x", "format": "zip"}, {"archive": "seoka-2026-01-01-10-00-00", "format": "rar"},
                {"archive": "seoka-2026-01-01-10-00-00", "format": "tar.gz", "password": "x"},
                {"archive": "seoka-2026-01-01-10-00-00", "format": "ha"}):
        assert api(app, "POST", "/api/downloads", bad)[0] == 400


def _check_delete(app):
    assert api(app, "POST", "/api/archives/delete", {"names": []})[0] == 400
    assert api(app, "POST", "/api/archives/delete", {"names": ["fehlt"]})[0] == 400
    st, job, _ = api(app, "POST", "/api/archives/delete", {"names": ["seoka-2026-01-01-10-00-00"], "compact": True})
    assert st == 200
    j = wait_job(app, job["id"])
    assert j.state == "ok" and "1 gelöscht" in j.message
    assert [a["name"] for a in repo.archives(force=True)] == ["seoka-2026-01-02-10-00-00"]
    downloads.cleanup()


def test_archives_delete_download(app, ssh_key):
    app.store.upsert({"name": "seoka", "public_key": ssh_key})
    src = make_source({"a.txt": "hallo", "d/b.txt": "welt"})
    borg_create("seoka-2026-01-01-10-00-00", src, timestamp="2026-01-01T09:00:00")
    borg_create("seoka-2026-01-02-10-00-00", src, timestamp="2026-01-02T09:00:00")
    st, body, _ = api(app, "GET", "/api/archives")
    assert st == 200 and [a["name"] for a in body["archives"]][0] == "seoka-2026-01-02-10-00-00"
    assert "homeassistant" in body["clients"] and "per_client" in body["space"]
    _check_downloads(app)
    _check_delete(app)


def test_download_build_errors(app, monkeypatch):
    it = {"token": "t" * 24, "fmt": "7z", "filename": "x.7z", "state": "läuft"}
    monkeypatch.setattr(downloads.util, "free_bytes", lambda: 0)
    downloads._build(it, {"name": "x", "size": 10}, "")
    assert it["state"] == "fehler" and "Platz" in it["message"]
    monkeypatch.setattr(downloads.util, "free_bytes", lambda: 10**12)
    downloads._build(it, {"name": "gibtsnicht", "size": 10}, "pw")
    assert it["state"] == "fehler" and "Entpacken" in it["message"]
    with pytest.raises(downloads.DownloadError):
        downloads.stream_targz("gibtsnicht", io.BytesIO())
    downloads._items["alt"] = {"expires": 0, "state": "bereit", "path": os.path.join(downloads._dir(), "alt")}
    open(downloads._items["alt"]["path"], "w").close()
    os.makedirs(os.path.join(downloads._dir(), "rest"))
    downloads.cleanup()
    assert "alt" not in downloads._items and os.listdir(downloads._dir()) == []


def test_maintenance_and_jobs(app, ssh_key, monkeypatch):
    app.store.upsert({"name": "seoka", "public_key": ssh_key, "retention": "custom", "keep": {"daily": 1}})
    src = make_source({"a": "1"})
    for d in (1, 2):
        borg_create(f"seoka-2026-01-0{d}-10-00-00", src, timestamp=f"2026-01-0{d}T09:00:00")
    app.store.set_settings({"check": "daily"})
    st, job, _ = api(app, "POST", "/api/run", {"action": "maintenance"})
    j = wait_job(app, job["id"])
    assert j.state == "ok", j.message
    assert len(repo.archives(force=True)) == 1
    m = util.read_json(main.maintenance.MAINT_FILE, {})
    assert m["repo"]["steps"] == ["compact", "check"] and m["repos"]["seoka"]["message"] == "1 gelöscht"
    st, job, _ = api(app, "POST", "/api/run", {"action": "check", "name": "seoka"})
    assert wait_job(app, job["id"]).state == "ok"
    monkeypatch.setattr(main.maintenance, "compact", lambda: main.maintenance.DEFERRED)
    monkeypatch.setattr(main.maintenance, "check", lambda d: "check: kaputt")
    assert app.maintenance(force_check=True) == "Fehler bei: Repo"
    monkeypatch.setattr(main.maintenance, "compact", lambda: "compact: x")
    app.maintenance()
    app.on_command("maintenance")
    app.on_command("check")
    app.on_command("unbekannt")
    jobs = [j for j in app.jobs.all() if j.kind == "maintenance"]
    for j in jobs:
        wait_job(app, j.id)
    boom = app.jobs.start("x", "Absturz", lambda: 1 / 0)
    assert wait_job(app, boom.id).state == "fehler"
    assert app.delete_archives(["fehlt"]) == "0 gelöscht"
    monkeypatch.setattr(main.maintenance, "compact", lambda: main.maintenance.DEFERRED)
    assert "nächsten Wartung" in app.delete_archives([repo.archives(force=True)[0]["name"]], compact=True)
    monkeypatch.setattr(util, "is_mounted", lambda: False)
    with pytest.raises(RuntimeError):
        app.maintenance()
    with pytest.raises(RuntimeError):
        app.delete_archives(["x"])


def test_repo_turn_waits_for_direct_writer(app):
    path = os.path.join(repo.SESSIONS, "c.1.json")
    util.write_json(path, {"client": "c", "pid": os.getpid(), "state": "sichert", "mode": "direkt"})
    done = threading.Event()

    def worker():
        with app.repo_turn():
            done.set()
    t = threading.Thread(target=worker)
    t.start()
    assert not done.wait(0.5)
    os.unlink(path)
    assert done.wait(10)
    t.join()


def test_resume_rename(app, ssh_key, monkeypatch):
    app.store.upsert({"name": "seoka", "public_key": ssh_key})
    src = make_source({"a": "1"})
    borg_create("seoka-2026-01-01-10-00-00", src, timestamp="2026-01-01T09:00:00")
    app.resume_rename()
    assert not any(j.kind == "rename" for j in app.jobs.all()), "alles passt: nichts umzubenennen"
    app.store.set_settings({"archive_template": "{clientname}_{now:YYYYMMDD}"})
    app.resume_rename()
    job = next(j for j in app.jobs.all() if j.kind == "rename")
    assert wait_job(app, job.id).state == "ok"
    assert [a["name"] for a in repo.archives(force=True)] == ["seoka_20260101"]
    borg_create("voellig-fremd", src)
    app.resume_rename()
    monkeypatch.setattr(repo, "archives", lambda **kw: (_ for _ in ()).throw(repo.RepoError("x")))
    app.resume_rename()


def test_format_and_mount_errors(app, monkeypatch):
    calls = []
    monkeypatch.setattr(disks, "format_disk", lambda *a: calls.append(a))
    assert api(app, "POST", "/api/format", {"confirm": "falsch"})[0] == 400
    assert api(app, "POST", "/api/format", {"confirm": "sdz", "filesystem": "ntfs"})[0] == 400
    assert api(app, "POST", "/api/format", {"confirm": "sdz", "label": "viel zu lang!!"})[0] == 400
    st, job, _ = api(app, "POST", "/api/format", {"confirm": "sdz", "filesystem": "xfs"})
    assert st == 200 and wait_job(app, job["id"]).state == "ok"
    assert calls == [(app.disk_value, False, "xfs", "borgbackup")]
    monkeypatch.setattr(disks, "overview", lambda v: [{"name": "sdz"}])
    assert api(app, "GET", "/api/disks")[1]["disks"] == [{"name": "sdz"}]
    monkeypatch.setattr(disks, "mount", lambda v: (_ for _ in ()).throw(disks.DiskError("weg")))
    assert app.mount() is False and app.disk_error == "weg"
    app.disk_value = ""
    assert app.mount() is False
    assert api(app, "POST", "/api/format", {"confirm": "sdz"})[0] == 400
    monkeypatch.setattr(main.repo, "ensure", lambda *a: 1 / 0)
    app.prepare_repo()
    assert app.repo_error


def test_status_publish_and_scheduler(app, monkeypatch):
    published = []
    app.mqtt = SimpleNamespace(links={"x": 1}, publish_state=lambda s, r: published.append((s, r)))
    app.refresh_status(force=True)
    assert published and published[-1][0]["mounted"] is True
    app.mqtt = SimpleNamespace(links={"x": 1}, publish_state=lambda s, r: 1 / 0)
    app.publish()
    app.mqtt = SimpleNamespace(links={}, publish_state=lambda s, r: 1 / 0)
    app.publish()
    monkeypatch.setattr(app.archive_status, "refresh", lambda force=False: 1 / 0)
    monkeypatch.setattr(haagent, "status", lambda: 1 / 0)
    app.refresh_status()
    monkeypatch.setattr(main.usage.tracker, "snapshot", lambda items: 1 / 0)
    assert "error" in app.usage_summary()
    assert app.usage_items() == [] or app.usage_items() is None
    monkeypatch.setattr(main.transfer, "status", lambda: 1 / 0)
    assert app._buffer_state() is None
    t = app._next_maintenance()
    assert (t.hour, t.minute) == (4, 30) and t > util.now()
    _run_one_scheduler_round_with_due_maintenance(app, monkeypatch)


def _run_one_scheduler_round_with_due_maintenance(app, monkeypatch):
    monkeypatch.setattr(main.smart, "read", lambda dev: {"state": "OK"})
    monkeypatch.setattr(app, "_next_maintenance", lambda: util.now())
    started = []
    monkeypatch.setattr(app.jobs, "start", lambda kind, label, fn: started.append(kind))
    monkeypatch.setattr(app, "refresh_status", lambda force=False: None)
    monkeypatch.setattr(app.wake, "wait", lambda t: app.stopping.set())
    app.scheduler()
    assert started == ["maintenance"] and app.smart == {"state": "OK"}


def test_run_and_shutdown(app, monkeypatch):
    for name in ("serve", "announce"):
        monkeypatch.setattr(haapi, name, lambda: None)
    monkeypatch.setattr(main.web, "serve", lambda a: None)
    monkeypatch.setattr(main.supervisor, "mqtt", lambda: None)
    monkeypatch.setattr(main.threading, "Thread", lambda **kw: SimpleNamespace(start=lambda: None))
    monkeypatch.setattr(app, "_stop_borg", lambda: None)
    app.stopping.set()
    app.run()
    assert not app.sshd.running
    fake = SimpleNamespace(start=lambda: None, stop=lambda: None, repo_names=None, label="mq")
    monkeypatch.setattr(main.supervisor, "mqtt", lambda: {"host": "mq"})
    monkeypatch.setattr(main.mqtt, "Mqtt", lambda *a, **kw: fake)
    monkeypatch.setattr(main.disks, "umount", lambda: (_ for _ in ()).throw(disks.DiskError("belegt")))
    app.run()
    assert fake.repo_names == ["homeassistant"] and not app.mqtt.links
    assert main.borg_version().startswith("borg 1.4")
    assert main.App._borg_running() in (True, False)


def test_stop_borg(monkeypatch):
    seq = iter([SimpleNamespace(returncode=0)] * 3 + [SimpleNamespace(returncode=1)])
    calls = []
    monkeypatch.setattr(main.util, "run", lambda cmd: calls.append(cmd) or next(seq))
    monkeypatch.setattr(main.time, "sleep", lambda s: None)
    main.App._stop_borg(SimpleNamespace())
    assert calls[0][:2] == ["pkill", "-TERM"]
    calls.clear()
    monkeypatch.setattr(main.util, "run", lambda cmd: calls.append(cmd) or SimpleNamespace(returncode=0))
    main.App._stop_borg(SimpleNamespace())
    assert calls[-1][:2] == ["pkill", "-KILL"]


def test_main_entry(monkeypatch):
    seen = []
    monkeypatch.setattr(main.App, "run", lambda self: seen.append(self))
    monkeypatch.setattr(main.signal, "signal", lambda *a: None)
    main.main()
    assert len(seen) == 1


def test_identity_and_network_settings(app, monkeypatch, ssh_key):
    from borgsrv import identity
    identity._state.update(conflict=None, last=None)
    shutil.rmtree(identity.disk_dir(), ignore_errors=True)
    assert api(app, "POST", "/api/identity", {"keep": "disk"})[0] == 409, "ohne Abgleich keine Kopie auf der Platte"
    assert app.sync_identity() == "saved"
    assert api(app, "GET", "/api/state")[1]["identity"]["on_disk"] is True
    assert api(app, "POST", "/api/identity", {"keep": "x"})[0] == 400
    restarted = []
    monkeypatch.setattr(app, "apply_mqtt", lambda: restarted.append(1))
    monkeypatch.setattr(haapi, "announce", lambda: None)
    assert api(app, "POST", "/api/identity", {"keep": "disk"})[0] == 200 and restarted
    assert api(app, "POST", "/api/identity", {"keep": "data"})[0] == 200
    with pytest.raises(ValueError):
        app.resolve_identity("x")
    monkeypatch.setattr(main.identity, "sync", lambda: (_ for _ in ()).throw(OSError("ro")))
    assert app.sync_identity() is None
    _check_ha_lan_and_own_mqtt_broker(app, monkeypatch)


def _check_ha_lan_and_own_mqtt_broker(app, monkeypatch):
    restarted = []
    monkeypatch.setattr(app, "apply_mqtt", lambda: restarted.append(1))
    own = {"host": "192.168.178.97", "user": "borg", "password": "geheim"}
    st, s, _ = api(app, "POST", "/api/settings", {"mqtt_brokers": [own]})
    assert st == 200 and "ha_lan" not in s and "geheim" not in json.dumps(s)
    assert s["mqtt_brokers"][1]["password_set"] is True
    assert restarted == [1]
    assert api(app, "POST", "/api/settings", {"buffer_gib": 4})[0] == 200 and restarted == [1]
    shown = api(app, "GET", "/api/settings")[1]
    assert "geheim" not in json.dumps(shown) and shown["mqtt_connected"] == {}
    assert shown["client_names"] == ["homeassistant"] and "clients" in shown["mqtt_data_groups"]
    assert shown["buffer_recommendation"] is None
    assert api(app, "POST", "/api/settings", {"mqtt_brokers": [{"host": "a b"}]})[0] == 400
    assert app.sources.get("ha").lan_open() is False, "ohne HA-Client auf einem anderen Gerät bleibt das LAN zu"
    monkeypatch.setattr(web.supervisor, "self_info", lambda: {"hostname": "abc-borg", "network": {"8775/tcp": 8775}})
    a = api(app, "GET", "/api/ha-agent")[1]
    assert "lan" not in a and a["lan_port"] == 8775 and a["lan_hosts"] == ["192.168.1.5"]
    assert a["client_host"] == ""
    assert api(app, "POST", "/api/clients", {"name": "pi", "kind": "ha"})[0] == 200
    assert app.sources.get("ha").lan_open() is True


def test_mqtt_brokers_follow_settings(app, monkeypatch):
    made, stopped, retired = [], [], []

    class Fake:
        def __init__(self, cfg, cb, version, selection, client_id, label):
            made.append((cfg, selection, client_id))
            self.label = label
            self.repo_names = None
            self.connected = threading.Event()

        def start(self):
            pass

        def stop(self):
            stopped.append(self.label)
            raise OSError("weg")

        def retire(self):
            retired.append(self.label)
            raise OSError("weg")

    monkeypatch.setattr(main.mqtt, "Mqtt", Fake)
    monkeypatch.setattr(main.supervisor, "mqtt", lambda: {"host": "core-mosquitto"})
    app.apply_mqtt()
    assert made[-1][0]["host"] == "core-mosquitto" and made[-1][2] == "borg_server-homeassistant"
    assert made[-1][1] == {"data": ["disk", "smart", "maintenance", "clients"], "clients": None}
    sup = mqttbrokers.supervisor_broker()
    own = {"name": "Haupt-HA", "host": "mq.lan", "port": 8883, "tls": True, "data": ["clients"], "clients": ["a"]}
    app.store.set_settings({"mqtt_brokers": [sup, own]})
    app.apply_mqtt()
    assert len(made) == 2, "unveränderter Supervisor-Broker bleibt verbunden"
    assert made[-1][0] == {"host": "mq.lan", "port": 8883, "username": "", "password": "", "ssl": True}
    assert made[-1][1] == {"data": ["clients"], "clients": ["a"]}
    assert set(app.mqtt.status()) == {"homeassistant", made[-1][2].split("-", 1)[1]}
    own_id = made[-1][2].split("-", 1)[1]
    app.store.set_settings({"mqtt_brokers": [sup, {**own, "id": own_id, "data": ["disk"]}]})
    app.apply_mqtt()
    assert stopped == ["Haupt-HA"] and made[-1][1]["data"] == ["disk"]
    app.store.set_settings({"mqtt_brokers": [{**sup, "enabled": False}]})
    monkeypatch.setattr(main.supervisor, "mqtt", lambda: None)
    app.apply_mqtt()
    assert sorted(retired) == ["Haupt-HA", "Home Assistant (dieser Host)"] and app.mqtt.links == {}
    app.store.set_settings({"mqtt_brokers": [sup]})
    app.apply_mqtt()
    assert app.mqtt.links == {}, "ohne Mosquitto kein Supervisor-Broker"


def test_mount_hint_for_new_host(app, monkeypatch):
    monkeypatch.setattr(disks, "mount", lambda v: (_ for _ in ()).throw(disks.DiskError("Platte 'x' nicht gefunden. Angesteckt?")))
    assert app.mount() is False and "App-Konfiguration" in app.disk_error


def test_replace_client_key_via_ui(app, ssh_key, other_ssh_key, caplog):
    caplog.set_level(logging.INFO, logger="borg")
    api(app, "POST", "/api/clients", {"name": "handy", "public_key": ssh_key})
    st, c, _ = api(app, "POST", "/api/clients/handy/key", {"public_key": other_ssh_key})
    assert st == 200 and c["fingerprint"] == ssh.fingerprint(other_ssh_key) and c["setup"]["repo"]
    keys = open(ssh.AUTH_FILE).read()
    assert ssh_key.split()[1] not in keys and other_ssh_key.split()[1] in keys
    assert "Schlüssel für Client 'handy' ersetzt" in caplog.text
    assert api(app, "POST", "/api/clients/handy/key", {"public_key": other_ssh_key})[0] == 400
    assert api(app, "POST", "/api/clients/homeassistant/key", {"public_key": ssh_key})[0] == 400
    assert api(app, "POST", "/api/clients/fehlt/key", {"public_key": ssh_key})[0] == 404
    caplog.clear()
    assert api(app, "POST", "/api/clients/handy", {"public_key": ssh_key})[0] == 200
    assert "Schlüssel für Client 'handy' ersetzt" in caplog.text, "auch über Bearbeiten protokolliert"
    caplog.clear()
    assert api(app, "POST", "/api/clients/handy", {"overdue_hours": 2})[0] == 200
    assert "ersetzt" not in caplog.text


def test_ha_client_needs_lan_port(app, monkeypatch):
    st, err, _ = api(app, "POST", "/api/clients", {"name": "pi", "kind": "ha"})
    assert st == 400 and "Port" in err["error"]
    assert api(app, "GET", "/api/state")[1]["lan_port"] is None


def test_set_lan_port(app, monkeypatch):
    saved, restarts = [], []
    monkeypatch.setattr(web.supervisor, "set_lan_port", lambda c, h: saved.append((c, h)) or True)
    monkeypatch.setattr(web.supervisor, "restart_self", lambda: restarts.append(1))
    monkeypatch.setattr(web.threading, "Timer", lambda delay, fn: type("T", (), {"start": lambda self: fn()})())
    for bad in ("x", 80, 70000, 2222):
        assert api(app, "POST", "/api/ha-port", {"port": bad})[0] == 400
    st, r, _ = api(app, "POST", "/api/ha-port", {"port": "8776"})
    assert st == 200 and r == {"port": 8776, "restart": True}
    assert saved == [(8775, 8776)] and restarts == [1]
    monkeypatch.setattr(web.supervisor, "set_lan_port", lambda c, h: False)
    assert api(app, "POST", "/api/ha-port", {"port": 8776})[0] == 502


def test_ha_client_via_ui(app, monkeypatch):
    monkeypatch.setenv("LAN_PORT_8775", "8775")
    st, c, _ = api(app, "POST", "/api/clients", {"name": "pi", "kind": "ha", "overdue_hours": 30})
    assert st == 200 and c["kind"] == "ha" and c["setup"]["token"], "Token einmal direkt nach dem Anlegen"
    assert c["setup"]["token"] in c["setup"]["script"] and "token_hash" not in c
    assert app.sources.get("ha").client_for_token(c["setup"]["token"])["name"] == "pi"
    again = api(app, "GET", "/api/clients/pi")[1]
    assert again["setup"]["token"] is None and c["setup"]["token"] not in again["setup"]["script"]
    st, renewed, _ = api(app, "POST", "/api/clients/pi/token", {})
    assert st == 200 and renewed["setup"]["token"] not in (None, c["setup"]["token"])
    assert app.sources.get("ha").client_for_token(c["setup"]["token"]) is None
    assert api(app, "POST", "/api/clients/homeassistant/token", {})[0] == 400
    assert "Erkennung" in api(app, "GET", "/api/clients/homeassistant")[1]["setup"]["script"]
    assert api(app, "DELETE", "/api/clients/homeassistant")[0] == 400
    state = api(app, "GET", "/api/state")[1]
    assert {n: c["kind"] for n, c in ((c["name"], c) for c in state["clients"])} == {"homeassistant": "ha", "pi": "ha"}
    assert state["repos"]["pi"]["ha"]["pending"] == 0 and state["repos"]["pi"]["overdue"] is False
    assert [k["kind"] for k in state["kinds"]] == ["ssh", "sync", "ha", "shelly", "fritzbox"]
    assert "pi" in api(app, "GET", "/api/archives")[1]["clients"]
    assert api(app, "DELETE", "/api/clients/pi")[0] == 200


def test_backup_key_via_ui(app, ssh_key, caplog, monkeypatch):
    monkeypatch.setenv("LAN_PORT_8775", "8775")
    secret = "AB12-CD34-EF56-GH78-IJ90-KL12-MN34"
    assert api(app, "POST", "/api/clients", {"name": "pi", "kind": "ha"})[0] == 200
    assert api(app, "POST", "/api/clients", {"name": "laptop", "public_key": ssh_key})[0] == 200
    assert api(app, "GET", "/api/clients/pi")[1]["backup_key"]["set"] is False
    st, c, _ = api(app, "POST", "/api/clients/pi/backup-key", {"key": secret})
    assert st == 200 and c["backup_key"]["set"] is True and secret not in json.dumps(c)
    assert "Verschlüsselung an lassen" in c["setup"]["script"]
    state = api(app, "GET", "/api/state")[1]
    assert {x["name"]: x.get("backup_key", {}).get("set") for x in state["clients"]} == \
        {"homeassistant": False, "pi": True, "laptop": None}
    assert secret not in json.dumps(state) and secret not in caplog.text
    assert api(app, "POST", "/api/clients/pi/backup-key", {"key": " "})[0] == 400
    assert api(app, "POST", "/api/clients/laptop/backup-key", {"key": secret})[0] == 400
    assert api(app, "POST", "/api/clients/fehlt/backup-key", {"key": secret})[0] == 404
    st, c, _ = api(app, "DELETE", "/api/clients/pi/backup-key")
    assert st == 200 and c["backup_key"]["set"] is False


DEVICE = "FUE5QDC-VTPMQ4W-EKHCJNW-655HK5X-UY6LRXV-UNKT23F-B4VYRWC-PUEV3A2"


def test_sync_client_needs_its_own_port(app, monkeypatch):
    st, err, _ = api(app, "POST", "/api/clients", {"name": "handy", "kind": "sync"})
    assert st == 400 and "Syncthing" in err["error"]
    monkeypatch.setattr(web.supervisor, "set_lan_port", lambda c, h: True)
    monkeypatch.setattr(web.threading, "Timer", lambda delay, fn: type("T", (), {"start": lambda self: None})())
    monkeypatch.setenv("LAN_PORT_8775", "8775")
    assert api(app, "POST", "/api/sync-port", {"port": 8775})[0] == 400, "Port schon für HA vergeben"
    assert api(app, "POST", "/api/sync-port", {"port": 22000})[1] == {"port": 22000, "restart": True}


def test_sync_client_via_ui(app, monkeypatch):
    monkeypatch.setenv("LAN_PORT_22000", "22000")
    st, c, _ = api(app, "POST", "/api/clients", {"name": "handy", "kind": "sync", "title": "Handy"})
    assert st == 200 and c["kind"] == "sync" and c["device_id"] == ""
    assert c["setup"]["address"] == "tcp://192.168.1.5:22000" and c["setup"]["server_id"] is None
    assert "tcp://192.168.1.5:22000" in c["setup"]["script"]
    state = api(app, "GET", "/api/state")[1]
    assert state["sync_port"] == 22000 and state["sync"]["clients"] == {} and state["sync"]["device_id"] is None
    assert api(app, "POST", "/api/clients/handy/device", {"device_id": "kaputt"})[0] == 400
    assert api(app, "POST", "/api/clients/nix/device", {"device_id": DEVICE})[0] == 400
    st, c, _ = api(app, "POST", "/api/clients/handy/device", {"device_id": DEVICE.lower().replace("-", "")})
    assert st == 200 and c["device_id"] == DEVICE
    st, c, _ = api(app, "POST", "/api/clients/handy", {"title": "Mein Handy", "retention": "standard"})
    assert st == 200 and c["device_id"] == DEVICE and c["display_name"] == "Mein Handy"
    assert api(app, "POST", "/api/clients/handy/device", {"device_id": ""})[1]["device_id"] == ""


def test_sync_qr_comes_from_syncthing(app, monkeypatch):
    assert api(app, "GET", "/api/sync/qr", raw=True)[0] == 503
    monkeypatch.setattr(app.sources.get("sync").inbox.syncthing, "device_id", lambda: DEVICE)
    monkeypatch.setattr(app.sources.get("sync").inbox.syncthing, "qr_png", lambda text: b"\x89PNG-" + text.encode())
    st, body, r = api(app, "GET", "/api/sync/qr", raw=True)
    assert st == 200 and body == b"\x89PNG-" + DEVICE.encode() and r.getheader("Content-Type") == "image/png"

    def broken(text):
        raise syncthing.SyncthingError("weg")
    monkeypatch.setattr(app.sources.get("sync").inbox.syncthing, "qr_png", broken)
    assert api(app, "GET", "/api/sync/qr", raw=True)[0] == 502


def test_removing_a_sync_client_removes_its_inbox(app, monkeypatch):
    monkeypatch.setenv("LAN_PORT_22000", "22000")
    api(app, "POST", "/api/clients", {"name": "handy", "kind": "sync"})
    inbox_dir = syncthing.inbox("handy")
    os.makedirs(os.path.join(inbox_dir, "Kamera"))
    assert api(app, "DELETE", "/api/clients/handy")[0] == 200
    assert not os.path.exists(inbox_dir)


def test_legacy_options_are_migrated_at_start_and_logged(app, ssh_key, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="borg")
    stored = {"maintenance_time": "04:30", "label": "borgbackup", "format_erase": False,
              "clients": [{"name": "alt", "public_key": ssh_key, "prune": False},
                          {"name": "kaputt", "public_key": "x", "prune": False}]}
    monkeypatch.setattr(main.legacyoptions.supervisor, "stored_options", lambda: stored)
    monkeypatch.setattr(main.legacyoptions.supervisor, "replace_options", lambda options: False)
    app._migrate_legacy_options()
    assert app.store.get("alt")["retention"] == "alle"
    assert "Clients aus der alten App-Konfiguration übernommen: alt." in caplog.text
    assert "Client „kaputt“ aus der alten App-Konfiguration nicht übernommen" in caplog.text
    assert "Alte App-Optionen ließen sich nicht entfernen: label, format_erase." in caplog.text
    caplog.clear()
    stored["clients"] = [{"name": "alt", "public_key": ssh_key}]
    monkeypatch.setattr(main.legacyoptions.supervisor, "replace_options", lambda options: True)
    app._migrate_legacy_options()
    assert "Clients aus der alten App-Konfiguration gibt es schon: alt." in caplog.text
    assert "Alte App-Optionen entfernt: clients, label, format_erase." in caplog.text


def test_shellys_via_ui(app, monkeypatch, request):
    device = FakeShelly()
    request.addfinalizer(device.stop)
    st, c, _ = api(app, "POST", "/api/clients", {"name": "kueche", "kind": "shelly", "address": device.address})
    assert st == 200 and c["name"] == "shelly-kueche" and "nichts einzurichten" in c["setup"]["script"]
    state = api(app, "GET", "/api/state")[1]
    assert "shelly-kueche" in state["shelly"]["clients"] and state["shelly"]["running"] is None
    in_range = shelly.addresses_in_range
    monkeypatch.setattr(shelly, "addresses_in_range", lambda text: [device.address] if text else [])
    st, r, _ = api(app, "POST", "/api/shelly/scan", {"range": "egal"})
    assert st == 200 and r["found"][0]["client"] == "shelly-kueche"
    monkeypatch.delenv("HOME_NETWORK", raising=False)
    assert api(app, "POST", "/api/shelly/scan", {})[0] == 400, "Heimnetz unbekannt und kein Bereich"
    monkeypatch.setenv("HOME_NETWORK", "192.168.178.0/24")
    st, r, _ = api(app, "POST", "/api/shelly/scan", {})
    assert st == 200 and r["whole_network"] and r["range"] == "192.168.178.0/24"
    monkeypatch.setattr(shelly, "addresses_in_range", in_range)
    assert api(app, "POST", "/api/shelly/scan", {"range": "kaputt"})[0] == 400
    assert api(app, "POST", "/api/clients/shelly-kueche/shelly-now", {})[0] == 200
    assert "shelly-kueche" in app.sources.get("shelly").worker.requested
    assert api(app, "POST", "/api/clients/homeassistant/shelly-now", {})[0] == 400
    os.makedirs(shellybackup.work_dir("shelly-kueche"))
    assert api(app, "DELETE", "/api/clients/shelly-kueche")[0] == 200
    assert not os.path.exists(shellybackup.work_dir("shelly-kueche"))
    assert json.dumps(state).count("geheim") == 0


def test_fritzbox_client_via_ui(app, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="borg")
    st, err, _ = api(app, "POST", "/api/clients", {"name": "7520", "kind": "fritzbox"})
    assert st == 400 and "Fritzbox" in err["error"]
    monkeypatch.setattr(web.supervisor, "set_lan_port", lambda c, h: True)
    monkeypatch.setattr(web.threading, "Timer", lambda delay, fn: type("T", (), {"start": lambda self: None})())
    monkeypatch.setenv("LAN_PORT_22000", "22000")
    assert api(app, "POST", "/api/mail-port", {"port": 22000})[0] == 400, "Port schon für Syncthing vergeben"
    assert api(app, "POST", "/api/mail-port", {"port": 2525})[1] == {"port": 2525, "restart": True}
    monkeypatch.setenv("LAN_PORT_2525", "2525")
    st, c, _ = api(app, "POST", "/api/clients", {"name": "7520", "kind": "fritzbox", "title": "Fritzbox Flur"})
    password = c["setup"]["password"]
    assert st == 200 and c["name"] == "fritzbox-7520" and c["has_password"] and password in c["setup"]["script"]
    assert c["setup"]["server"] == "192.168.1.5:2525" and "mail_password_hash" not in c
    assert app.sources.get("fritzbox").mailbox.client_for_login("fritzbox-7520", password)["name"] == "fritzbox-7520"
    again = api(app, "GET", "/api/clients/fritzbox-7520")[1]
    assert again["setup"]["password"] is None and password not in again["setup"]["script"]
    st, renewed, _ = api(app, "POST", "/api/clients/fritzbox-7520/mail-password", {})
    assert st == 200 and renewed["setup"]["password"] not in (None, password)
    assert app.sources.get("fritzbox").mailbox.client_for_login("fritzbox-7520", password) is None
    assert api(app, "POST", "/api/clients/homeassistant/mail-password", {})[0] == 400
    state = api(app, "GET", "/api/state")[1]
    assert state["mail_port"] == 2525 and "fritzbox-7520" in state["fritzbox"]["clients"]
    assert password not in json.dumps(state) and password not in caplog.text
    os.makedirs(os.path.join(fritzmail.work_dir("fritzbox-7520"), "20261215-090000-000000"))
    assert api(app, "DELETE", "/api/clients/fritzbox-7520")[0] == 200
    assert "Noch nicht archivierte Fritzbox-Sicherungen gelöscht" in caplog.text


def test_vault_in_the_ui(app, monkeypatch):
    from borgsrv import vault
    assert api(app, "POST", "/api/vault/master-key", {})[0] == 400
    st, shown, _ = api(app, "POST", "/api/vault/master-key", {"confirm": True})
    assert st == 200 and len(shown["key"].replace(" ", "")) == 64
    assert api(app, "POST", "/api/vault/start-over", {"confirm": "ja"})[0] == 400
    assert api(app, "POST", "/api/vault/start-over", {"confirm": "NEU"})[0] == 409
    assert api(app, "GET", "/api/state")[1]["vault"]["status"] == "open"

    restarted = []
    monkeypatch.setattr(app, "apply_mqtt", lambda: restarted.append("mqtt"))
    monkeypatch.setattr(haapi, "announce", lambda: restarted.append("ha"))
    app.started.set()
    token = haapi.token()
    os.unlink(vault.KEY_FILE)
    assert vault.reload() == vault.LOCKED
    assert api(app, "GET", "/api/state")[1]["vault"]["status"] == "locked"
    assert api(app, "POST", "/api/vault/master-key", {"confirm": True})[0] == 409
    assert api(app, "POST", "/api/vault/unlock", {"key": "0" * 64})[0] == 400
    assert api(app, "POST", "/api/vault/unlock", {"key": shown["key"]})[0] == 200
    assert haapi.token() == token and restarted == ["ha", "mqtt"]

    os.unlink(vault.KEY_FILE)
    vault.reload()
    assert api(app, "POST", "/api/vault/start-over", {"confirm": "NEU"})[0] == 200
    assert haapi.token() != token, "neuer Tresor, neues Token"


def test_start_waits_for_the_master_key(app):
    from borgsrv import vault
    os.unlink(vault.KEY_FILE)
    vault.reload()
    app.stopping.set()
    assert app._take_identity_from_disk_then_mirror_new_keys() is False
