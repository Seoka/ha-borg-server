# SPDX-License-Identifier: GPL-3.0-or-later
"""Syncthing-Eingang: echtes Syncthing als Server und als „Handy“, Abgleich, Annahme der Ordner, Archiv."""

import datetime as dt
import json
import os
import subprocess
import threading
import time
import urllib.request
from contextlib import contextmanager

import pytest
from borgsrv import core, naming, repo, sources, store, util, vault
from borgsrv.sources import ssh
from borgsrv.sources.syncthing import inbox, syncthing

PHONE_GUI = "127.0.0.1:8385"
PHONE_KEY = "phone-test-key"
NOW = dt.datetime(2026, 12, 6, 12, 0, tzinfo=dt.timezone.utc)
SERVER_ID = "FUE5QDC-VTPMQ4W-EKHCJNW-655HK5X-UY6LRXV-UNKT23F-B4VYRWC-PUEV3A2"
OTHER_ID = "QO2NRAA-P2TRX4U-W4KHOYL-Z46L2MX-C4ABFQB-LACHNUN-MQKTJB6-TUX2IQV"


def test_device_id_is_normalized():
    raw = OTHER_ID.lower().replace("-", " ")
    assert syncthing.normalized_device_id(raw) == OTHER_ID
    for bad in ("", "123", OTHER_ID[:-1], OTHER_ID.replace("Q", "1")):
        with pytest.raises(ValueError):
            syncthing.normalized_device_id(bad)


def test_folder_dir_names_are_readable_and_unique():
    assert syncthing.folder_dir_name("Camera", "abc", set()) == "Camera"
    assert syncthing.folder_dir_name("Camera", "abc", {"Camera"}) == "Camera-2"
    assert syncthing.folder_dir_name("Camera", "abc", {"Camera", "Camera-2"}) == "Camera-3"
    assert syncthing.folder_dir_name("../WhatsApp/Media", "x", set()) == "_WhatsApp_Media"
    assert syncthing.folder_dir_name("", "sm-s918b_photos", set()) == "sm-s918b_photos"
    assert syncthing.folder_dir_name("...", "id/with/slash", set()) == "id_with_slash"
    assert syncthing.folder_dir_name("Borg: Handy", "x", set()) == "Borg_Handy"
    assert syncthing.folder_dir_name("Fotos Übersicht", "x", set()) == "Fotos Übersicht"


def test_wanted_device_maps_allowed_addresses():
    client = {"device_id": OTHER_ID, "allowed_from": "192.168.1.0/24, 10.0.0.5"}
    wanted = syncthing.wanted_device(client, "Handy")
    assert wanted["allowedNetworks"] == ["192.168.1.0/24", "10.0.0.5/32"]
    assert wanted["addresses"] == ["dynamic"] and not wanted["autoAcceptFolders"] and not wanted["introducer"]
    assert syncthing.wanted_device({"device_id": OTHER_ID}, "x")["allowedNetworks"] == []


def _folder(seq=5, state="idle", need=0, files=3, fid="cam"):
    return {"id": fid, "label": "Kamera", "path": "/x/" + fid, "state": state, "need_bytes": need,
            "global_files": files, "global_bytes": 100, "sequence": seq, "error": ""}


def _memory(**kw):
    return {"archived": {}, "observed": {}, "changed_at": None, "last_archive": None, **kw}


def _ago(seconds):
    return util.iso(NOW - dt.timedelta(seconds=seconds))


def test_reason_to_archive_waits_for_sync_and_quiet():
    view = {"paired": True, "connected": True, "folders": [_folder()]}
    assert inbox.reason_to_archive(_memory(changed_at=_ago(10)), view, NOW) is None, "Ruhezeit läuft noch"
    assert inbox.reason_to_archive(_memory(changed_at=_ago(600)), view, NOW) == "neue oder geänderte Dateien"
    for busy in (_folder(state="syncing"), _folder(need=10), _folder(state="scanning")):
        assert inbox.reason_to_archive(_memory(changed_at=_ago(600)), {**view, "folders": [busy]}, NOW) is None
    assert inbox.reason_to_archive(_memory(), {**view, "paired": False}, NOW) is None
    assert inbox.reason_to_archive(_memory(), {**view, "folders": []}, NOW) is None
    assert inbox.reason_to_archive(_memory(), {**view, "folders": [_folder(files=0)]}, NOW) is None, "leer"


def test_reason_to_archive_at_most_hourly_and_daily_heartbeat():
    view = {"paired": True, "connected": False, "last_seen": _ago(60), "folders": [_folder()]}
    recent = _memory(changed_at=_ago(600), last_archive=_ago(1800), archived={"cam": 4})
    assert inbox.reason_to_archive(recent, view, NOW) is None, "höchstens einmal je Stunde"
    unchanged = _memory(last_archive=_ago(25 * 3600), archived={"cam": 5})
    assert inbox.reason_to_archive(unchanged, view, NOW) == "täglicher Stand, nichts geändert"
    away = {**view, "last_seen": _ago(26 * 3600)}
    assert inbox.reason_to_archive(unchanged, away, NOW) is None, "Gerät nicht da: überfällig statt Archiv"
    fresh = _memory(last_archive=_ago(3600), archived={"cam": 5})
    assert inbox.reason_to_archive(fresh, view, NOW) is None


def test_observe_restarts_quiet_time_only_on_change():
    memory = _memory()
    view = {"folders": [_folder(seq=1)]}
    inbox.observe(memory, view, NOW)
    assert memory["changed_at"] == util.iso(NOW)
    inbox.observe(memory, view, NOW + dt.timedelta(minutes=5))
    assert memory["changed_at"] == util.iso(NOW)
    inbox.observe(memory, {"folders": [_folder(seq=2)]}, NOW + dt.timedelta(minutes=6))
    assert memory["changed_at"] == util.iso(NOW + dt.timedelta(minutes=6))


def test_store_validates_sync_clients():
    st = store.Store()
    c = st.upsert({"name": "handy", "kind": "sync", "public_key": "ignored", "allowed_mode": "range",
                   "allowed_from": "192.168.1.0/24"})
    assert c["kind"] == "sync" and c["device_id"] == "" and "public_key" not in c
    assert c["kind"] == "sync" and not ssh.is_ssh(c)
    assert _source(st, "sync").core.clients("sync") == [c] and not [x for x in st.clients() if ssh.is_ssh(x)]
    with pytest.raises(store.ValidationError):
        st.upsert({"name": "h2", "kind": "sync", "allowed_mode": "range", "allowed_from": "192.168.*"})
    with pytest.raises(store.ValidationError):
        st.upsert({"name": "h3", "kind": "sync", "allowed_mode": "detected"})
    with pytest.raises(store.ValidationError):
        st.upsert({"name": "h4", "kind": "sync", "device_id": "kaputt"})
    assert _source(st, "sync").pair_device("handy", OTHER_ID)["device_id"] == OTHER_ID
    st.upsert({"name": "tablet", "kind": "sync"})
    with pytest.raises(store.ValidationError, match="handy"):
        _source(st, "sync").pair_device("tablet", OTHER_ID)
    with pytest.raises(store.ValidationError):
        _source(st, "sync").pair_device("homeassistant", OTHER_ID)
    with pytest.raises(store.ValidationError, match="Geräte-ID"):
        ssh.replace_key(st, "handy", "ssh-ed25519 AAAA")
    assert store.public_view(st.get("handy"))["device_id"] == OTHER_ID
    assert _source(st, "sync").pair_device("handy", "")["device_id"] == ""
    ssh.write_authorized_keys(st.clients(), True)
    assert open(ssh.AUTH_FILE).read() == ""


def _api(address, key, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://{address}/{path}", data=data, method=method,
                                 headers={"X-API-Key": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        content = r.read()
    return json.loads(content) if content.strip() else None


def _wait(condition, what, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = condition()
        if result:
            return result
        time.sleep(0.5)
    raise AssertionError(f"Zeitüberschreitung: {what}")


@contextmanager
def _phone(tmp_path):
    home = tmp_path / "phone"
    camera = home / "Camera"
    camera.mkdir(parents=True)
    (camera / "IMG_0001.jpg").write_bytes(os.urandom(200_000))
    (camera / "IMG_0002.jpg").write_bytes(b"zweites Bild")
    env = {**os.environ, "STGUIAPIKEY": PHONE_KEY, "STNODEFAULTFOLDER": "1", "HOME": str(home)}
    proc = subprocess.Popen(["syncthing", "serve", f"--config={home}/cfg", f"--data={home}/db", "--no-browser",
                             "--no-restart", "--no-upgrade", f"--gui-address=http://{PHONE_GUI}"],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        phone_id = _wait(lambda: _safe(lambda: _api(PHONE_GUI, PHONE_KEY, "GET", "rest/system/status")["myID"]),
                         "Handy-Syncthing startet")
        _api(PHONE_GUI, PHONE_KEY, "PATCH", "rest/config/options",
             {**syncthing.OPTIONS, "listenAddresses": ["tcp://127.0.0.1:22001"]})
        yield phone_id, camera
    finally:
        proc.terminate()
        proc.wait(20)


def _safe(fn):
    try:
        return fn()
    except OSError:
        return None


def _phone_shares_camera_with(server_id, camera):
    _api(PHONE_GUI, PHONE_KEY, "PUT", f"rest/config/devices/{server_id}",
         {"deviceID": server_id, "name": "Borg Server", "addresses": ["tcp://127.0.0.1:22000"]})
    _api(PHONE_GUI, PHONE_KEY, "PUT", "rest/config/folders/handy-kamera",
         {"id": "handy-kamera", "label": "Kamera", "path": str(camera), "type": "sendonly",
          "devices": [{"deviceID": server_id}], "fsWatcherEnabled": False, "rescanIntervalS": 3600})


@pytest.fixture
def worker(borg_repo, monkeypatch):
    monkeypatch.setattr(inbox, "QUIET_SECONDS", 0)
    monkeypatch.setattr(inbox, "MIN_INTERVAL_SECONDS", 0)
    st = store.Store()
    changes = []

    @contextmanager
    def repo_turn():
        with repo.write_lock:
            yield

    template = naming.DEFAULT_TEMPLATE
    w = inbox.Inbox(core.Core(st, lambda: template, st.client_names, lambda: changes.append(1), repo_turn,
                                threading.Lock()))
    yield w
    w.stop()


def test_phone_pairs_shares_a_folder_and_the_inbox_becomes_an_archive(worker, tmp_path):
    os.chmod(util.DATA_DIR, 0o700)
    worker.tick()
    assert not worker.syncthing.running, "ohne Syncthing-Client läuft kein Syncthing"
    worker.core.store.upsert({"name": "handy", "kind": "sync"})
    worker.tick()
    assert worker.syncthing.running and worker.syncthing.device_id()
    assert os.stat(util.DATA_DIR).st_mode & 0o777 == 0o710, "borg kommt nur hindurch, liest /data nicht"
    options = worker.syncthing.api("GET", "rest/config/options")
    assert not options["globalAnnounceEnabled"] and not options["relaysEnabled"] and not options["natEnabled"]
    assert options["urAccepted"] == -1 and options["listenAddresses"] == ["tcp://0.0.0.0:22000"]
    assert worker.syncthing.qr_png("x").startswith(b"\x89PNG")
    assert os.path.exists(os.path.join(util.DATA_DIR, "syncthing", "cert.pem"))
    assert os.path.exists(os.path.join(util.MOUNT_POINT, ".borgsrv", "identity", "keys.kdbx"))
    assert not os.path.exists(os.path.join(util.MOUNT_POINT, ".borgsrv", "identity", "syncthing", "key.pem"))
    link = os.path.join(util.DATA_DIR, "syncthing", "key.pem")
    assert os.path.islink(link) and os.readlink(link) == vault.runtime_path(syncthing.KEY_SECRET)
    assert vault.read(syncthing.KEY_SECRET).startswith(b"-----BEGIN")

    with _phone(tmp_path) as (phone_id, camera):
        _phone_shares_camera_with(worker.syncthing.device_id(), camera)
        _wait(lambda: worker.tick() or worker.pending, "Handy meldet sich")
        assert worker.pending[0]["device_id"] == phone_id
        assert worker.view()["clients"]["handy"]["paired"] is False

        _source(worker.core.store, "sync").pair_device("handy", phone_id)
        _wait(lambda: worker.tick() or _archives("handy"), "Ordner angenommen, abgeglichen und gesichert")
        folder_dir = os.path.join(syncthing.inbox("handy"), "Kamera")
        assert sorted(os.listdir(folder_dir)) == [".stfolder", "IMG_0001.jpg", "IMG_0002.jpg"]
        view = worker.view()
        assert view["pending"] == [] and view["clients"]["handy"]["connected"]
        assert view["clients"]["handy"]["folders"][0]["label"] == "Kamera"
        first = _archives("handy")
        assert len(first) == 1 and _archive_files(first[0]) == ["Kamera/IMG_0001.jpg", "Kamera/IMG_0002.jpg"]

        worker.tick()
        assert len(_archives("handy")) == 1, "nichts geändert, kein neues Archiv"

        (camera / "IMG_0002.jpg").unlink()
        (camera / "IMG_0003.jpg").write_bytes(b"drittes Bild")
        _api(PHONE_GUI, PHONE_KEY, "POST", "rest/db/scan?folder=handy-kamera")
        _wait(lambda: worker.tick() or len(_archives("handy")) == 2, "Änderung gesichert")
        assert _archive_files(_archives("handy")[-1]) == ["Kamera/IMG_0001.jpg", "Kamera/IMG_0003.jpg"]
        assert "Kamera/IMG_0002.jpg" in _archive_files(first[0]), "älteres Archiv behält Gelöschtes"

        worker.core.store.delete("handy")
        worker.tick()
        assert not worker.syncthing.running
    assert syncthing.remove_inbox("handy") and not os.path.exists(syncthing.inbox("handy"))
    assert not syncthing.remove_inbox("handy")


def test_reconcile_drops_devices_and_folders_of_removed_clients(worker):
    worker.core.store.upsert({"name": "handy", "kind": "sync", "device_id": OTHER_ID})
    worker.tick()
    st = worker.syncthing
    assert [d["deviceID"] for d in st.api("GET", "rest/config/devices") if d["deviceID"] != st.device_id()] == [OTHER_ID]
    st.api("PUT", "rest/config/folders/fremd", {"id": "fremd", "path": "/tmp/fremd", "type": "receiveonly",
                                                "devices": [{"deviceID": SERVER_ID}]})
    st.reconcile(worker.clients(), store.display_name)
    assert [f["id"] for f in st.api("GET", "rest/config/folders")] == []
    worker.core.store.upsert({"name": "handy", "title": "Mein Handy", "allowed_mode": "static",
                         "allowed_from": "192.168.1.7"}, original_name="handy")
    worker.tick()
    device = st.api("GET", f"rest/config/devices/{OTHER_ID}")
    assert device["name"] == "Mein Handy" and device["allowedNetworks"] == ["192.168.1.7/32"]
    _source(worker.core.store, "sync").pair_device("handy", "")
    worker.tick()
    assert [d["deviceID"] for d in st.api("GET", "rest/config/devices")] == [st.device_id()]
    assert worker.view()["clients"]["handy"] == {"paired": False, "connected": False, "address": "",
                                                  "last_seen": None, "folders": []}


def test_folder_id_of_another_client_is_not_taken(worker, caplog):
    worker.core.store.upsert({"name": "a", "kind": "sync", "device_id": OTHER_ID})
    worker.core.store.upsert({"name": "b", "kind": "sync", "device_id": SERVER_ID})
    st = worker.syncthing
    st._my_id = "SELF"
    st._warn_taken("cam", worker.core.store.get("b"), {"id": "cam", "devices": [{"deviceID": OTHER_ID}]},
                   {OTHER_ID: worker.core.store.get("a"), SERVER_ID: worker.core.store.get("b")})
    assert "gehört schon zu „a“" in caplog.text


def test_tick_without_disk_stops_syncthing(worker, monkeypatch):
    worker.core.store.upsert({"name": "handy", "kind": "sync"})
    worker.tick()
    assert worker.syncthing.running
    monkeypatch.setattr(util, "is_mounted", lambda: False)
    worker.tick()
    assert not worker.syncthing.running and worker.view()["clients"] == {}


def test_errors_are_logged_once(worker, caplog):
    worker._fail(RuntimeError("kaputt"))
    worker._fail(RuntimeError("kaputt"))
    assert caplog.text.count("kaputt") == 1 and worker.view()["error"] == "kaputt"


def test_api_errors_name_the_call(worker):
    worker.syncthing.api_key = "falsch"
    with pytest.raises(syncthing.SyncthingError, match="rest/system/status"):
        worker.syncthing.api("GET", "rest/system/status")


def _archives(client):
    repo.invalidate()
    return [a["name"] for a in repo.archives(template=naming.DEFAULT_TEMPLATE, clients=["handy"])
            if a["client"] == client]


def _archive_files(name):
    r = util.borg(["list", "--format", "{path}{NL}", f"{repo.REPO}::{name}"])
    assert r.returncode == 0, r.stderr
    return sorted(p for p in r.stdout.splitlines() if p.endswith(".jpg"))


def _source(st, kind):
    return sources.Sources(core.Core(st)).get(kind)
