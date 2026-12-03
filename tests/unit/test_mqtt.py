# SPDX-License-Identifier: GPL-3.0-or-later
import json
from types import SimpleNamespace

import paho.mqtt.client as paho
import pytest
from borgsrv import mqtt


class FakeClient:
    def __init__(self):
        self.published = {}
        self.calls = []

    def username_pw_set(self, u, p):
        self.calls.append(("auth", u, p))

    def tls_set(self):
        self.calls.append(("tls",))

    def will_set(self, topic, payload, retain):
        self.calls.append(("will", topic, payload))

    def connect_async(self, host, port, keepalive):
        self.calls.append(("connect", host, port))

    def loop_start(self):
        self.calls.append(("loop",))

    def loop_stop(self):
        self.calls.append(("stop",))

    def disconnect(self):
        self.calls.append(("disconnect",))

    def subscribe(self, topic):
        self.calls.append(("sub", topic))

    def publish(self, topic, payload, retain=False):
        self.published[topic] = payload
        return SimpleNamespace(wait_for_publish=lambda t: None)


@pytest.fixture
def m(monkeypatch):
    fake = FakeClient()
    monkeypatch.setattr(mqtt, "_client", lambda client_id="borg_server": fake)
    cmds = []
    return mqtt.Mqtt({"host": "mq", "port": "1884", "username": "u", "password": "p", "ssl": True},
                     cmds.append, "0.5.6"), fake, cmds


def test_real_client_uses_api_v2():
    c = mqtt._client("borg_server-x")
    assert c._callback_api_version == paho.CallbackAPIVersion.VERSION2 and c._client_id == b"borg_server-x"


def test_lifecycle(m):
    q, fake, cmds = m
    assert ("auth", "u", "p") in fake.calls and ("tls",) in fake.calls
    q.start()
    assert ("connect", "mq", 1884) in fake.calls
    q._on_connect(fake, None, {}, paho.ReasonCode(paho.PacketTypes.CONNACK, "Not authorized"))
    assert not q.connected.is_set()
    q.repo_names = ["seoka-dev"]
    q._on_connect(fake, None, {}, paho.ReasonCode(paho.PacketTypes.CONNACK, "Success"))
    assert q.connected.is_set()
    assert fake.published[mqtt.AVAIL] == "online"
    cfg = json.loads(fake.published["homeassistant/sensor/borg_seoka_dev_last_backup/config"])
    assert cfg["state_topic"] == "borg_server/repo/seoka-dev" and cfg["device"]["via_device"] == "borg_server"
    q._on_message(fake, None, SimpleNamespace(topic="borg_server/cmd/maintenance"))
    assert cmds == ["maintenance"]
    q.on_command = lambda c: 1 / 0
    q._on_message(fake, None, SimpleNamespace(topic="borg_server/cmd/check"))
    q._on_disconnect(fake, None, {}, 0)
    assert not q.connected.is_set()
    q.stop()
    assert fake.published[mqtt.AVAIL] == "offline" and ("disconnect",) in fake.calls


def test_publish_state(m):
    q, fake, _ = m
    q.publish_state({"x": 1}, {"a": {}})
    assert "borg_server/state" not in fake.published, "nicht verbunden"
    q.connected.set()
    repos = {"a": {"last_backup": "t", "archives": 3, "size": 2**30, "space": {"exclusive": 2**31, "shared": 0},
                   "maintenance": {"state": "fehler", "message": "kaputt"}, "active": {"state": "sichert"},
                   "overdue": True},
             "b": {"state": "fehler", "error": "repo"}}
    q.publish_state({"free_gib": 1}, repos)
    a = json.loads(fake.published["borg_server/repo/a"])
    assert a == {"last_backup": "t", "archives": 3, "size_gib": 1.0, "exclusive_gib": 2.0, "shared_gib": 0.0,
                 "maintenance": "fehler", "overdue": True, "running": True, "error_flag": True, "error": "kaputt"}
    b = json.loads(fake.published["borg_server/repo/b"])
    assert b["exclusive_gib"] is None and b["error"] == "repo" and b["maintenance"] == "unbekannt"
    without_b = {"a": {}}
    q.publish_state({}, without_b)
    assert fake.published["homeassistant/sensor/borg_b_archives/config"] == ""
    assert fake.published["borg_server/repo/b"] == ""
    assert q.repo_names == ["a"]


def test_stop_tolerates_errors(m):
    q, fake, _ = m

    def boom(*a, **kw):
        raise OSError("weg")
    fake.publish = boom
    q.stop()


def _connected(monkeypatch, selection, repo_names=("a", "b")):
    fake = FakeClient()
    monkeypatch.setattr(mqtt, "_client", lambda client_id="borg_server": fake)
    q = mqtt.Mqtt({"host": "mq"}, lambda c: None, "1", selection, label="Haupt-HA")
    q.repo_names = list(repo_names)
    q._on_connect(fake, None, {}, paho.ReasonCode(paho.PacketTypes.CONNACK, "Success"))
    return q, fake


def _announced(fake, component, uid):
    return bool(fake.published.get(f"homeassistant/{component}/{uid}/config"))


def test_only_selected_groups_are_announced_and_others_removed(monkeypatch):
    q, fake = _connected(monkeypatch, {"data": ["smart", "clients"], "clients": ["a"]})
    assert _announced(fake, "sensor", "borg_server_smart") and _announced(fake, "sensor", "borg_server_disk_temperature")
    for component, uid in (("sensor", "borg_server_free_space"), ("sensor", "borg_server_last_maintenance"),
                           ("button", "borg_server_maintenance"), ("sensor", "borg_b_archives")):
        assert fake.published[f"homeassistant/{component}/{uid}/config"] == "", uid
    assert _announced(fake, "sensor", "borg_a_archives")
    assert ("sub", "borg_server/cmd/#") not in fake.calls, "ohne Wartung keine Befehle"
    q.publish_state({"free_gib": 5, "smart": "OK", "temperature": 30, "last_maintenance": "t"},
                    {"a": {"archives": 2}, "b": {"archives": 3}})
    assert json.loads(fake.published["borg_server/state"]) == {"smart": "OK", "temperature": 30}
    assert json.loads(fake.published["borg_server/repo/a"])["archives"] == 2
    assert fake.published["borg_server/repo/b"] == "", "nicht gewählter Client bekommt keine Daten"


def test_clients_only_without_server_device(monkeypatch):
    q, fake = _connected(monkeypatch, {"data": ["clients"], "clients": None})
    cfg = json.loads(fake.published["homeassistant/sensor/borg_a_archives/config"])
    assert "via_device" not in cfg["device"], "Server-Gerät gibt es auf diesem Broker nicht"
    assert fake.published["borg_server/state"] == ""
    q.publish_state({"free_gib": 5}, {"a": {}, "b": {}})
    assert fake.published["borg_server/state"] == "" and fake.published["borg_server/repo/b"]


def test_nothing_selected(monkeypatch):
    q, fake = _connected(monkeypatch, {"data": [], "clients": None})
    assert not any(v for k, v in fake.published.items() if k.endswith("/config"))
    assert q.selected_repos(["a"]) == []


def test_server_fields():
    state = {"free_gib": 1, "mounted": True, "smart": "OK", "smart_detail": {}, "temperature": 30,
             "last_maintenance": "t", "maintenance_state": "ok", "maintenance_repo": "r"}
    assert mqtt.server_fields(state, ["disk", "smart", "maintenance", "clients"]) == state
    assert mqtt.server_fields(state, ["disk"]) == {"free_gib": 1, "mounted": True}
    assert mqtt.server_fields(state, ["maintenance"]) == {"last_maintenance": "t", "maintenance_state": "ok",
                                                          "maintenance_repo": "r"}


def test_retire_removes_everything(monkeypatch):
    q, fake = _connected(monkeypatch, {"data": ["disk", "smart", "maintenance", "clients"], "clients": None})
    assert _announced(fake, "button", "borg_server_check")
    q.retire()
    assert not any(v for k, v in fake.published.items() if k.endswith("/config"))
    assert fake.published["borg_server/state"] == "" and fake.published[mqtt.AVAIL] == "offline"


def test_retire_when_not_connected_or_failing(monkeypatch, m):
    q, fake, _ = m
    q.retire()
    assert ("disconnect",) in fake.calls
    q.connected.set()
    q._clear_server_groups = lambda groups: 1 / 0
    q.retire()


def test_hub_isolates_broken_broker(monkeypatch):
    hub = mqtt.Hub(lambda c: None, "1")
    good = SimpleNamespace(label="gut", published=[], publish_state=lambda s, r: good.published.append(s))
    bad = SimpleNamespace(label="kaputt", publish_state=lambda s, r: 1 / 0)
    hub.links = {"a": bad, "b": good}
    hub.publish_state({"x": 1}, {})
    assert good.published == [{"x": 1}]
