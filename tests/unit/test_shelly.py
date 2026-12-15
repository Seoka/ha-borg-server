# SPDX-License-Identifier: GPL-3.0-or-later
"""Shellys sichern: Abfrage, Nachtfenster, Vollsicherung mit Neustart, Fehler, Oberfläche (gegen eine Fake-Shelly)."""

import datetime as dt
import io
import json
import os
import threading
import time
import zipfile
from contextlib import contextmanager

import pytest
from borgsrv import (
    archivestatus,
    core,
    downloads,
    naming,
    repo,
    sources,
    store,
    supervisor,
    util,
)
from borgsrv.sources import shelly as shelly_source
from borgsrv.sources import ssh
from borgsrv.sources.shelly import options, shelly, shellybackup
from conftest import as_borg
from fakeshelly import FakeShelly, seven_zip

NIGHT = dt.datetime(2026, 12, 7, 3, 35).astimezone()
WINDOW = ("03:30", "06:30")
BACKUP_FILES = ["backup/conf9.json", "backup/manifest.json"]
DAY = dt.datetime(2026, 12, 7, 14, 0).astimezone()


class Clock:
    def __init__(self):
        self.set(NIGHT)

    def set(self, moment):
        self.base, self.started = moment, time.monotonic()

    def now(self):
        return self.base + dt.timedelta(seconds=time.monotonic() - self.started)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(util, "now", c.now)
    return c


@pytest.fixture
def device():
    d = FakeShelly(reboot_seconds=0.3)
    yield d
    d.stop()


@pytest.fixture
def worker(borg_repo, clock, monkeypatch):
    monkeypatch.setattr(shellybackup, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(shellybackup, "REBOOT_TIMEOUT_SECONDS", 5)
    st = store.Store()
    changes = []

    @contextmanager
    def repo_turn():
        with repo.write_lock:
            yield

    w = shellybackup.Shellys(core.Core(st, lambda: naming.DEFAULT_TEMPLATE, st.client_names,
                                       lambda: changes.append(1), repo_turn, threading.Lock()))
    w.changes = changes
    return w


@pytest.fixture
def events(monkeypatch, device):
    fired = []

    def fire(event_type, data):
        fired.append({"type": event_type, "boots": device.boots, **data})
        return True
    monkeypatch.setattr(supervisor, "fire_event", fire)
    return fired


def _add(worker, device, name="kueche", **extra):
    return worker.core.store.upsert({"name": name, "kind": "shelly", "address": device.address, **extra})


def _archives(name):
    found = repo.archives(force=True, template=naming.DEFAULT_TEMPLATE, clients=store.Store().client_names())
    return [a["name"] for a in found if a.get("client") == name]


def _files(archive):
    r = as_borg("borg", "list", "--format", "{path}{NL}", f"{repo.REPO}::{archive}", env={**os.environ, **util.borg_env()})
    assert r.returncode == 0, r.stderr
    return sorted(p for p in r.stdout.splitlines() if "." in os.path.basename(p))


def _memory(name):
    return util.read_json(shellybackup.state_file(), {})[name]


def test_addresses_in_range():
    assert shelly.addresses_in_range("192.168.178.70-72") == ["192.168.178.70", "192.168.178.71", "192.168.178.72"]
    assert shelly.addresses_in_range("192.168.178.88-192.168.178.89") == ["192.168.178.88", "192.168.178.89"]
    assert shelly.addresses_in_range("10.0.0.0/30") == ["10.0.0.1", "10.0.0.2"]
    assert shelly.addresses_in_range("10.0.0.5") == ["10.0.0.5"]
    assert shelly.addresses_in_range(" ") == []
    for wrong in ("192.168.178.80-70", "kaputt", "10.0.0.0/16", "10.0.0.1-10.0.9.1"):
        with pytest.raises(ValueError):
            shelly.addresses_in_range(wrong)


def test_names_and_busy_reasons():
    assert shelly.suggested_client_name("Küche Schalter", "shellyplus1-abc") == "shelly-kueche-schalter"
    assert shelly.suggested_client_name("", "shellyplus1-abc") == "shelly-plus1-abc"
    assert shelly.suggested_client_name("Shelly Bad", "x") == "shelly-bad"
    assert len(shelly.suggested_client_name("x" * 60, "x")) == 32
    assert shelly.file_name("Licht aus!") == "licht-aus" and shelly.file_name("") == "ohne-name"
    assert shelly.busy_reason({"switch:0": {"output": False, "apower": 1.2}, "sys": {}, "ts": 5}) is None
    assert shelly.busy_reason({"switch:0": {"output": True}}) == "Ausgang 1 ist eingeschaltet"
    assert shelly.busy_reason({"pm1:0": {"apower": 380.0}}) == "an Messung 1 fließen 380 W"
    assert shelly.busy_reason({"cover:0": {"state": "closing"}}) == "Rollladen 1 fährt gerade"
    assert shelly.component_name("sys") == "sys"
    lights_on = {"switch:0": {"output": True, "apower": 12.0}, "cover:0": {"state": "opening"}}
    assert shelly.busy_reason(lights_on, only_when_off=False, max_watts=None) is None
    assert shelly.busy_reason(lights_on, only_when_off=False, max_watts=10) == "an Ausgang 1 fließen 12 W"


def test_home_network_for_the_scan(monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "t")
    networks = {"interfaces": [
        {"primary": False, "ipv4": {"address": ["10.9.0.2/24"]}},
        {"primary": True, "ipv4": {"address": ["fe80::1/64", "192.168.178.97/16"]}},
    ]}
    monkeypatch.setattr(supervisor, "api", lambda path, **kw: networks if path == "/network/info" else None)
    assert supervisor.home_network() == "192.168.178.0/24", "Hauptschnittstelle, höchstens /24"
    networks["interfaces"] = [{"primary": True, "ipv4": {"address": ["8.8.8.8/24", "kaputt"]}}]
    monkeypatch.setenv("HOME_NETWORK", "10.1.1.0/28")
    assert supervisor.home_network() == "10.1.1.0/28"


def test_store_validates_shelly_clients():
    st = store.Store()
    c = st.upsert({"name": "kueche", "kind": "shelly", "address": "192.168.178.70"})
    assert c["name"] == "shelly-kueche" and c["reboot_allowed"] is True and c["kind"] == "shelly"
    assert c["kind"] == "shelly" and not ssh.is_ssh(c)
    assert store.public_view(c)["reboot_allowed"] is True
    assert (c["full_backup_from"], c["full_backup_to"], c["reboot_only_when_off"], c["reboot_max_watts"]) == \
        ("03:30", "06:30", True, 5)
    custom = st.upsert({**c, "full_backup_from": "22:00", "full_backup_to": "00:30", "reboot_only_when_off": False,
                        "reboot_max_watts": ""}, original_name="shelly-kueche")
    assert options.window(custom) == ("22:00", "00:30") and custom["reboot_max_watts"] is None
    assert options.options({"kind": "shelly"})["reboot_max_watts"] == 5, "alte Clients: Standardwerte"
    assert (c["address"], c["port"]) == ("192.168.178.70", 80) and options.endpoint(c) == "192.168.178.70"
    other_port = st.upsert({**c, "port": "8080"}, original_name="shelly-kueche")
    assert other_port["port"] == 8080 and options.endpoint(other_port) == "192.168.178.70:8080"
    old_style = {"kind": "shelly", "address": "10.0.0.5:18081"}
    assert options.host_port(old_style) == ("10.0.0.5", 18081), "alte Clients: Port in der Adresse"
    assert store.public_view({**old_style, "name": "shelly-alt"})["endpoint"] == "10.0.0.5:18081"
    split = st.upsert({"name": "flur", "kind": "shelly", "address": "10.0.0.6:81"})
    assert (split["address"], split["port"]) == ("10.0.0.6", 81), "Port aus der Adresse wird abgetrennt"
    st.delete("shelly-flur")
    with pytest.raises(store.ValidationError, match="Port"):
        st.upsert({**c, "port": "0"}, original_name="shelly-kueche")
    st.upsert({**c, "port": ""}, original_name="shelly-kueche")
    assert st.upsert({**c, "reboot_max_watts": "7,5"}, original_name="shelly-kueche")["reboot_max_watts"] == 7.5
    for wrong in ({"full_backup_from": "25:00"}, {"full_backup_to": "03:30"}, {"reboot_max_watts": "viel"},
                  {"reboot_max_watts": -1}):
        with pytest.raises(store.ValidationError):
            st.upsert({**c, **wrong}, original_name="shelly-kueche")
    assert st.upsert({"name": "shelly-bad", "kind": "shelly", "address": "192.168.178.71",
                      "reboot_allowed": False})["reboot_allowed"] is False
    for wrong in ("", "http://192.168.178.72", "192.168.178.72:99999", "a b"):
        with pytest.raises(store.ValidationError):
            st.upsert({"name": "x", "kind": "shelly", "address": wrong})
    with pytest.raises(store.ValidationError, match="gehört schon zu „shelly-kueche“"):
        st.upsert({"name": "doppelt", "kind": "shelly", "address": "192.168.178.70"})
    assert _source(st, "shelly").addresses() == {"192.168.178.70": "shelly-kueche", "192.168.178.71": "shelly-bad"}
    edited = st.upsert({**c, "title": "Küche"}, original_name="shelly-kueche")
    assert edited["name"] == "shelly-kueche" and edited["title"] == "Küche"
    ssh.write_authorized_keys(st.clients(), True)
    assert open(ssh.AUTH_FILE).read() == ""


def test_settings_for_shellys():
    st = store.Store()
    assert st.settings()["shelly_range"] == ""
    util.write_json(store.SETTINGS_FILE, {"shelly_time": "01:00"})
    s = st.set_settings({"shelly_range": "192.168.178.70-89"})
    assert s["shelly_range"] == "192.168.178.70-89" and "shelly_time" not in s, "alte globale Uhrzeit fällt weg"
    with pytest.raises(store.ValidationError):
        st.set_settings({"shelly_range": "irgendwas"})


def test_night_window_and_reasons():
    at = WINDOW
    assert shellybackup.window_start(NIGHT, at) == NIGHT.replace(minute=30)
    assert shellybackup.window_start(NIGHT.replace(hour=1), at).day == 6
    assert shellybackup.in_night(NIGHT, at) and shellybackup.in_night(NIGHT.replace(hour=6, minute=29), at)
    assert not shellybackup.in_night(NIGHT.replace(hour=6, minute=30), at) and not shellybackup.in_night(DAY, at)
    assert shellybackup.in_night(dt.datetime(2026, 12, 8, 0, 30).astimezone(), ("23:00", "01:00"))
    assert not shellybackup.in_night(dt.datetime(2026, 12, 8, 1, 0).astimezone(), ("23:00", "01:00"))
    assert shellybackup.window_length(("23:00", "01:00")) == dt.timedelta(hours=2)
    reason = shellybackup.reason_to_run
    done = {"archived_at": util.iso(NIGHT), "attempt_at": util.iso(NIGHT)}
    assert reason({}, NIGHT, at) == "täglicher Stand"
    assert reason(done, NIGHT, at) is None
    assert reason({**done, "zip_not_archived": True}, NIGHT, at, just_started=True) == "volles Backup noch nicht archiviert"
    assert reason(done, NIGHT + dt.timedelta(days=1), at) == "täglicher Stand"
    later = NIGHT + dt.timedelta(minutes=31)
    assert reason({**done, "pending": {"since": "x"}}, NIGHT, at) is None
    assert reason({**done, "pending": {"since": "x"}}, NIGHT, at, just_started=True) == "Vollsicherung fortsetzen"
    assert reason({**done, "pending": {"since": "x"}}, later, at) == "Vollsicherung fortsetzen"
    assert reason({**done, "pending": {"since": "x"}}, DAY, at) is None
    failed = {**done, "error": "weg"}
    assert reason(failed, NIGHT + dt.timedelta(minutes=10), at) is None
    assert reason(failed, NIGHT + dt.timedelta(minutes=31), at) == "erneuter Versuch"
    waiting = {**done, "try_again": True}
    assert reason(waiting, NIGHT + dt.timedelta(minutes=31), at) == "Vollsicherung nachholen"
    assert reason(waiting, DAY, at) is None
    leftover = {**done, "clear_device": True}
    assert reason(leftover, NIGHT + dt.timedelta(minutes=31), at) == "Backup vom Shelly entfernen"
    assert reason(leftover, DAY, at) is None


def test_night_run_saves_settings_and_full_backup(worker, device, clock):
    _add(worker, device)
    worker.tick()
    names = _archives("shelly-kueche")
    assert len(names) == 1
    assert _files(names[0]) == ["backup-info.json", *BACKUP_FILES, "json/config.json", "json/device-info.json",
                                "json/kvs.json", "json/schedules.json", "json/scripts.json",
                                "json/scripts/1-licht-aus.js", "json/webhooks.json"]
    assert "Sys.CreateBackup" in device.calls and device.boots == 2, "Backup bauen, danach vom Shelly entfernen"
    assert device.backup_created is None, "der Shelly bietet die ZIP nicht mehr an"
    assert device.backup_key, "nur verschlüsselt angefordert"
    work = shellybackup.work_dir("shelly-kueche")
    code = open(os.path.join(work, "json", "scripts", "1-licht-aus.js")).read()
    assert code == device.scripts[1][1], "langes Skript in Stücken vollständig geholt"
    memory = _memory("shelly-kueche")
    assert memory["full"]["cfg_rev"] == 7 and "pending" not in memory and "error" not in memory
    assert "clear_device" not in memory and "key" not in json.dumps(memory)
    assert open(os.path.join(work, "backup", "conf9.json")).read() == device.backup_files()["conf9.json"]
    view = worker.view()["clients"]["shelly-kueche"]
    assert view["supported"] and view["full"]["cfg_rev"] == 7 and view["model"] == device.model

    device.calls.clear()
    worker.tick()
    assert device.calls == [] and len(_archives("shelly-kueche")) == 1, "heute schon gesichert"

    clock.set(NIGHT + dt.timedelta(days=1))
    worker.tick()
    assert "Sys.CreateBackup" not in device.calls and len(_archives("shelly-kueche")) == 2, "nichts geändert, kein Neustart"
    assert set(BACKUP_FILES) <= set(_files(_archives("shelly-kueche")[-1])), "jedes Archiv ist vollständig"

    device.cfg_rev = 9
    clock.set(NIGHT + dt.timedelta(days=2))
    worker.tick()
    assert device.boots == 4 and _memory("shelly-kueche")["full"]["cfg_rev"] == 9


def test_no_reboot_by_day_and_only_when_idle(worker, device, clock):
    clock.set(DAY)
    _add(worker, device)
    worker.tick()
    assert len(_archives("shelly-kueche")) == 1 and "Shelly.Reboot" not in device.calls
    assert "backup/manifest.json" not in _files(_archives("shelly-kueche")[0])

    clock.set(NIGHT + dt.timedelta(days=1))
    device.output = True
    worker.tick()
    memory = _memory("shelly-kueche")
    assert memory["waiting"] == "Neustart verschoben: Ausgang 1 ist eingeschaltet" and memory["try_again"]
    assert "Shelly.Reboot" not in device.calls and len(_archives("shelly-kueche")) == 2

    device.output = False
    clock.set(NIGHT + dt.timedelta(days=1, minutes=31))
    worker.tick()
    assert device.boots == 2 and "waiting" not in _memory("shelly-kueche")
    assert len(_archives("shelly-kueche")) == 3, "neues volles Backup gibt ein neues Archiv"


def test_reboot_can_be_switched_off(worker, device):
    _add(worker, device, reboot_allowed=False)
    worker.tick()
    assert "Shelly.Reboot" not in device.calls
    memory = _memory("shelly-kueche")
    assert memory["waiting"].startswith("Neustart für diesen Shelly ausgeschaltet") and not memory["try_again"]


def test_device_without_backup_function(worker, device):
    device.supports_backup = False
    _add(worker, device)
    worker.tick()
    assert "Sys.CreateBackup" not in device.calls and len(_archives("shelly-kueche")) == 1
    assert worker.view()["clients"]["shelly-kueche"]["supported"] is False


def test_unreachable_shelly_is_skipped_and_shown_as_error(worker, device, clock):
    other = FakeShelly(name="Bad")
    try:
        _add(worker, device)
        _add(worker, other, name="bad")
        other.stop()
        worker.tick()
        assert len(_archives("shelly-kueche")) == 1 and _archives("shelly-bad") == []
        errors = worker.errors()
        assert list(errors) == ["shelly-bad"] and errors["shelly-bad"].startswith("Der Shelly antwortet nicht.")
        assert "Errno" not in errors["shelly-bad"]
        status = archivestatus.ArchiveStatus(worker.core.store, device_errors=worker.errors).refresh()
        assert status["shelly-bad"]["state"] == "fehler" and status["shelly-kueche"]["state"] == "ok"

        other.start()
        clock.set(NIGHT + dt.timedelta(minutes=10))
        worker.tick()
        assert _archives("shelly-bad") == [], "nicht sofort wieder"
        clock.set(NIGHT + dt.timedelta(minutes=35))
        worker.tick()
        assert len(_archives("shelly-bad")) == 1 and worker.errors() == {}
    finally:
        other.stop()


def test_app_restart_in_the_middle_of_a_full_backup(worker, device, clock):
    _add(worker, device)
    clock.set(DAY - dt.timedelta(days=1))
    worker.tick()
    clock.set(NIGHT)
    device.cfg_rev = 8
    key = shelly.create_backup(device.address).get("key")
    shelly.reboot(device.address)
    time.sleep(1)
    util.write_json(shellybackup.state_file(), {"shelly-kueche": {
        **_memory("shelly-kueche"), "pending": {"previous_created": None, "since": util.iso(NIGHT), "key": key}}})
    device.calls.clear()
    worker.tick()
    assert device.calls.count("Shelly.Reboot") == 1, "Backup war schon gebaut: nur holen und vom Shelly entfernen"
    memory = _memory("shelly-kueche")
    assert memory["full"]["cfg_rev"] == 8 and "pending" not in memory


def test_restart_before_the_reboot_asks_again(worker, device, clock):
    _add(worker, device)
    util.write_json(shellybackup.state_file(), {"shelly-kueche": {
        "archived_at": util.iso(NIGHT), "attempt_at": util.iso(NIGHT),
        "pending": {"previous_created": None, "since": util.iso(NIGHT)}}})
    worker.tick()
    assert device.calls.count("Shelly.Reboot") == 2 and "pending" not in _memory("shelly-kueche")


def test_failed_backup_is_reported_and_tried_at_most_twice(worker, device, clock):
    device.backup_fails = True
    _add(worker, device)
    worker.tick()
    memory = _memory("shelly-kueche")
    assert "Fehler beim Bauen" in memory["error"] and memory["pending"] and len(_archives("shelly-kueche")) == 1
    clock.set(NIGHT + dt.timedelta(minutes=40))
    worker.tick()
    clock.set(NIGHT + dt.timedelta(minutes=80))
    worker.tick()
    assert device.boots == 2
    assert _memory("shelly-kueche")["waiting"].startswith("Vollsicherung heute Nacht schon zweimal")


def test_no_new_backup_after_reboot_times_out(worker, device, monkeypatch):
    monkeypatch.setattr(shellybackup, "REBOOT_TIMEOUT_SECONDS", 0.5)
    device.reboot_seconds = 3
    _add(worker, device)
    worker.tick()
    assert "kein neues Backup" in _memory("shelly-kueche")["error"]


def test_by_hand_and_removal(worker, device, clock):
    clock.set(DAY)
    _add(worker, device)
    worker.tick()
    worker.request("shelly-kueche")
    worker.tick()
    assert len(_archives("shelly-kueche")) == 2 and "Shelly.Reboot" not in device.calls
    assert shellybackup.remove_work_dir("shelly-kueche") and not shellybackup.remove_work_dir("shelly-kueche")


def test_worker_loop_runs_and_stops(worker, device, monkeypatch):
    monkeypatch.setattr(shellybackup, "TICK_SECONDS", 0.05)
    _add(worker, device)
    stopping = threading.Event()
    worker.start(stopping)
    for _ in range(100):
        if _archives("shelly-kueche"):
            break
        time.sleep(0.1)
    stopping.set()
    worker.wake.set()
    assert _archives("shelly-kueche")


def test_rpc_errors(device):
    with pytest.raises(shelly.MethodMissing):
        shelly.rpc(device.address, "Gibt.Es.Nicht")
    device.stop()
    with pytest.raises(shelly.Unreachable):
        shelly.rpc(device.address, "Shelly.GetDeviceInfo", timeout=1)


def test_scan_finds_shellys(device):
    host, port = device.address.split(":")
    found = shelly.scan([device.address, f"{host}:{int(port) + 1}"])
    assert [d["address"] for d in found] == [device.address]
    assert found[0]["suggested_name"] == "shelly-kueche-schalter" and found[0]["supports_backup"] is True
    assert shelly.scan([]) == []


def test_stopping_during_the_reboot_keeps_the_full_backup_open(worker, device, monkeypatch):
    _add(worker, device)
    stopping = threading.Event()
    worker.stopping = stopping
    real_reboot = shelly.reboot

    def reboot_then_stop(address):
        real_reboot(address)
        stopping.set()
    monkeypatch.setattr(shelly, "reboot", reboot_then_stop)
    worker.tick()
    assert _archives("shelly-kueche") == [] and _memory("shelly-kueche")["pending"]


def test_full_backup_fetched_but_not_archived_is_archived_next_time(worker, device, monkeypatch):
    _add(worker, device)
    real_archive = shellybackup.create_archive

    def stopped(*args):
        raise RuntimeError("borg create: Received SIGTERM")
    monkeypatch.setattr(shellybackup, "create_archive", stopped)
    with pytest.raises(RuntimeError):
        worker.tick()
    assert _memory("shelly-kueche")["zip_not_archived"] and _archives("shelly-kueche") == []
    monkeypatch.setattr(shellybackup, "create_archive", real_archive)
    worker.just_started = True
    util.write_json(shellybackup.state_file(), {"shelly-kueche": {
        **_memory("shelly-kueche"), "archived_at": util.iso(util.now()), "attempt_at": util.iso(util.now())}})
    worker.tick()
    assert len(_archives("shelly-kueche")) == 1 and "zip_not_archived" not in _memory("shelly-kueche")
    assert set(BACKUP_FILES) <= set(_files(_archives("shelly-kueche")[0])) and device.boots == 2


def test_backup_stays_on_the_device_until_it_may_restart(worker, device, clock, monkeypatch):
    _add(worker, device)
    real_fetch = shellybackup.Shellys._fetch

    def fetch_then_switch_on(self, *args):
        real_fetch(self, *args)
        device.output = True
    monkeypatch.setattr(shellybackup.Shellys, "_fetch", fetch_then_switch_on)
    worker.tick()
    memory = _memory("shelly-kueche")
    assert device.boots == 1 and device.backup_created and memory["clear_device"]
    assert memory["waiting"].startswith("Backup liegt noch verschlüsselt auf dem Shelly")
    assert len(_archives("shelly-kueche")) == 1, "geholt ist geholt: schon archiviert"

    device.output = False
    clock.set(NIGHT + dt.timedelta(minutes=31))
    worker.tick()
    assert device.boots == 2 and device.backup_created is None and "clear_device" not in _memory("shelly-kueche")


def test_leftover_backup_on_the_device_is_removed_at_night(worker, device, clock):
    clock.set(DAY)
    _add(worker, device)
    worker.tick()
    shelly.rpc(device.address, "Sys.CreateBackup", {"encrypt": False})
    shelly.reboot(device.address)
    time.sleep(1)
    assert device.backup_created and device.boots == 1
    clock.set(NIGHT + dt.timedelta(days=1))
    worker.tick()
    assert device.backup_created is None
    clock.set(NIGHT + dt.timedelta(days=1, minutes=31))
    worker.tick()
    assert device.boots == 4 and _memory("shelly-kueche")["full"], "danach die eigene Vollsicherung"


def test_conditions_and_window_per_shelly(worker, device, clock):
    device.output, device.apower = True, 3.0
    _add(worker, device, reboot_only_when_off=False, full_backup_from="03:00", full_backup_to="04:00")
    worker.tick()
    assert device.boots == 2, "eingeschaltet ist hier erlaubt, 3 W unter der Grenze"
    other = FakeShelly(name="Schlafzimmer")
    try:
        _add(worker, other, name="schlafzimmer", full_backup_from="22:00", full_backup_to="23:00")
        worker.tick()
        assert other.boots == 0 and len(_archives("shelly-schlafzimmer")) == 1, "nur Einstellungen außerhalb des Fensters"
    finally:
        other.stop()


def test_download_as_shelly_backup(worker, device, tmp_path):
    _add(worker, device)
    worker.tick()
    archive = _archives("shelly-kueche")[0]
    it = {"token": "s" * 24, "fmt": "shelly", "filename": archive + "-shelly-backup.zip", "state": "läuft"}
    downloads._build(it, {"name": archive, "size": 10}, "")
    assert it["state"] == "bereit", it.get("message")
    out = tmp_path / "shelly.zip"
    with zipfile.ZipFile(it["path"]) as z:
        assert sorted(z.namelist()) == sorted(device.backup_files())
        assert json.loads(z.read("manifest.json"))["encrypt"] is False, "wieder ohne Schlüssel einspielbar"
        assert z.read("conf9.json").decode() == device.backup_files()["conf9.json"]
    with pytest.raises(store.ValidationError, match="kein volles Backup"):
        shelly_source._build_shelly_download(None, str(tmp_path / "leer"), str(out), lambda: None)
    old = tmp_path / "alt"
    old.mkdir()
    (old / "backup.zip").write_bytes(b"PK alt")
    shelly_source._build_shelly_download(None, str(old), str(out), lambda: None)
    assert out.read_bytes() == b"PK alt", "Archive vor 0.5.11 enthalten die ZIP selbst"
    found = [{"name": archive, "checkpoint": False, "client": "shelly-kueche"},
             {"name": "pc-1", "checkpoint": False, "client": "pc"}]
    assert downloads.start(archive, "shelly", "", found)["filename"] == archive + "-shelly-backup.zip"
    with pytest.raises(downloads.DownloadError, match="nur Archive von Shellys"):
        downloads.start("pc-1", "shelly", "", found)


def test_broken_backup_zip_is_an_error(tmp_path):
    with pytest.raises(shelly.ShellyError, match="keine gültige ZIP"):
        shellybackup.unpack_backup(b"kaputt", str(tmp_path / "b"))
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("a.json", "{}")
    assert shellybackup.unpack_backup(data.getvalue(), str(tmp_path / "b")) == [["a.json", zipfile.ZIP_STORED]]
    assert seven_zip(), "7-Zip gehört ins Image"


def test_watt_limit_instead_of_all_off(worker, device, clock):
    device.output, device.apower = True, 40.0
    _add(worker, device, reboot_only_when_off=False, reboot_max_watts=10)
    worker.tick()
    assert _memory("shelly-kueche")["waiting"] == "Neustart verschoben: an Ausgang 1 fließen 40 W"
    device.apower = 8.0
    clock.set(NIGHT + dt.timedelta(minutes=31))
    worker.tick()
    assert device.boots == 2, "eingeschaltet, aber unter der Grenze"


def test_all_off_ignores_the_watt_limit(worker, device):
    device.apower = 40.0
    _add(worker, device, reboot_only_when_off=True, reboot_max_watts=5)
    worker.tick()
    assert device.boots == 2, "„alles aus“ und „höchstens Watt“ schließen sich aus"


def test_home_assistant_hears_before_and_after_the_restarts(worker, device, events):
    _add(worker, device)
    worker.tick()
    assert [(e["phase"], e["boots"]) for e in events] == [("beginnt", 0), ("fertig", 2)], "einmal um beide Neustarte"
    assert events[0] == {"type": "borg_server_shelly_neustart", "boots": 0, "shelly": "kueche",
                         "client": "shelly-kueche", "adresse": device.address, "phase": "beginnt",
                         "grund": "Vollsicherung"}
    assert events[1]["erfolgreich"] is True and events[1]["grund"] == "Vollsicherung"

    events.clear()
    worker.request("shelly-kueche")
    worker.tick()
    assert events == [], "ohne Neustart kein Ereignis"


def test_restart_events_when_the_backup_is_removed_later(worker, device, clock, events, monkeypatch):
    _add(worker, device)
    real_fetch = shellybackup.Shellys._fetch

    def fetch_then_switch_on(self, *args):
        real_fetch(self, *args)
        device.output = True
    monkeypatch.setattr(shellybackup.Shellys, "_fetch", fetch_then_switch_on)
    worker.tick()
    assert [(e["phase"], e["boots"]) for e in events] == [("beginnt", 0), ("fertig", 1)]

    events.clear()
    device.output = False
    clock.set(NIGHT + dt.timedelta(minutes=31))
    worker.tick()
    assert [(e["phase"], e["boots"], e["grund"]) for e in events] == [
        ("beginnt", 1, "Backup vom Shelly entfernen"), ("fertig", 2, "Backup vom Shelly entfernen")]


def test_restart_event_after_a_failed_full_backup(worker, device, events, monkeypatch):
    monkeypatch.setattr(shellybackup, "REBOOT_TIMEOUT_SECONDS", 0.5)
    device.reboot_seconds = 3
    _add(worker, device)
    worker.tick()
    assert [e["phase"] for e in events] == ["beginnt", "fertig"] and events[1]["erfolgreich"] is False


def test_no_restart_event_by_day(worker, device, clock, events):
    clock.set(DAY)
    _add(worker, device)
    worker.tick()
    assert events == []


def _source(st, kind):
    return sources.Sources(core.Core(st)).get(kind)
