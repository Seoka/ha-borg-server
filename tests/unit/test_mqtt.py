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
    monkeypatch.setattr(mqtt, "_client", lambda: fake)
    cmds = []
    return mqtt.Mqtt({"host": "mq", "port": "1884", "username": "u", "password": "p", "ssl": True},
                     cmds.append, "0.5.6"), fake, cmds


def test_real_client_uses_api_v2():
    c = mqtt._client()
    assert c._callback_api_version == paho.CallbackAPIVersion.VERSION2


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
    q._on_message(fake, None, SimpleNamespace(topic="borg_server/cmd/check"))     # Fehler nur geloggt
    q._on_disconnect(fake, None, {}, 0)
    assert not q.connected.is_set()
    q.stop()
    assert fake.published[mqtt.AVAIL] == "offline" and ("disconnect",) in fake.calls


def test_publish_state(m):
    q, fake, _ = m
    q.publish_state({"x": 1}, {"a": {}})
    assert "borg_server/state" not in fake.published       # nicht verbunden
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
    q.publish_state({}, {"a": {}})          # b weg: Entitäten entfernen
    assert fake.published["homeassistant/sensor/borg_b_archives/config"] == ""
    assert fake.published["borg_server/repo/b"] == ""
    assert q.repo_names == ["a"]


def test_stop_tolerates_errors(m):
    q, fake, _ = m

    def boom(*a, **kw):
        raise OSError("weg")
    fake.publish = boom
    q.stop()
