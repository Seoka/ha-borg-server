# SPDX-License-Identifier: GPL-3.0-or-later
import os

import pytest
from borgsrv import core, mqttbrokers, naming, sources, store, util
from borgsrv.sources import ssh


@pytest.fixture
def st():
    return store.Store()


def test_validate_defaults_and_cleanup(ssh_key):
    c = store.validate({"name": "seoka", "public_key": ssh_key + "  ", "append_only": True,
                        "retention": "client", "keep": {"daily": "3", "weekly": "", "monthly": 0}})
    assert c["retention"] == "alle"
    assert "append_only" not in c
    assert c["keep"] == {"daily": 3}
    assert c["public_key"] == ssh_key
    assert c["created_at"]


@pytest.mark.parametrize("data, msg", [
    ({"name": "homeassistant"}, "reserviert"),
    ({"name": "Gross"}, "Name"),
    ({"name": "ok", "public_key": "ssh-ed25519 kaputt"}, "Public-Key"),
    ({"name": "ok", "retention": "nie"}, "Aufbewahrung"),
    ({"name": "ok", "keep": {"daily": "x"}}, "Zahl"),
    ({"name": "ok", "keep": {"daily": -1}}, "negativ"),
    ({"name": "ok", "keep_within": "7 Tage"}, "jünger"),
    ({"name": "ok", "retention": "custom"}, "mindestens eine Regel"),
    ({"name": "ok", "overdue_hours": "x"}, "Stunden"),
    ({"name": "ok", "overdue_hours": 99999}, "2160"),
    ({"name": "ok", "allowed_from": "evil\"host"}, "Feste Adresse"),
    ({"name": "ok", "allowed_mode": "range", "allowed_from": "evil\"host"}, "Adressbereich"),
    ({"name": "ok", "allowed_mode": "range"}, "Adressbereich"),
    ({"name": "ok", "allowed_mode": "detected"}, "Erlaubt von"),
    ({"name": "ok", "allowed_mode": "irgendwo"}, "Erlaubt von"),
    ({"name": "ok", "title": "x" * 41}, "Anzeigename"),
])
def test_validate_rejects(ssh_key, data, msg):
    data = {"public_key": ssh_key, **data}
    with pytest.raises(store.ValidationError, match=msg):
        store.validate(data)


def test_key_regex_alone_is_not_enough():
    assert not ssh.is_valid_public_key("ssh-ed25519 AAAAnichtbase64fürssh")
    assert ssh.fingerprint("kein key") == ""


def test_keep_rules():
    assert store.keep_rules({"retention": "alle"}) == {}
    assert store.keep_rules({"retention": "standard"}) == store.PRESETS["standard"]
    assert store.keep_rules({"retention": "custom", "keep": {"daily": 2, "weekly": 0, "x": 5}}) == {"daily": 2}


def test_crud(st, ssh_key):
    c = st.upsert({"name": "seoka", "public_key": ssh_key, "allowed_from": "10.0.0.0/8, 192.168.1.2"})
    assert c["allowed_from"] == "10.0.0.0/8,192.168.1.2"
    assert st.get("seoka")["name"] == "seoka"
    assert st.client_names() == ["homeassistant", "seoka"]
    with pytest.raises(store.ValidationError, match="schon"):
        st.upsert({"name": "seoka", "public_key": ssh_key})
    c = st.upsert({"name": "seoka", "overdue_hours": 5}, original_name="seoka")
    assert c["overdue_hours"] == 5 and c["public_key"] == ssh_key
    with pytest.raises(store.ValidationError, match="nicht ändern"):
        st.upsert({"name": "anders"}, original_name="seoka")
    with pytest.raises(store.ValidationError, match="gibt es nicht"):
        st.upsert({"name": "x"}, original_name="x")
    with pytest.raises(store.ValidationError, match="gehört schon"):
        st.upsert({"name": "zwei", "public_key": ssh_key.replace(" test", " anderer")})
    v = store.public_view(st.get("seoka"))
    assert v["fingerprint"].startswith("SHA256:")
    assert v["keep_effective"] == store.PRESETS["standard"]
    st.delete("seoka")
    assert [c["name"] for c in st.clients()] == ["homeassistant"], "der eigene HA-Client bleibt immer"
    with pytest.raises(store.ValidationError):
        st.delete("seoka")


def test_replace_key(st, ssh_key, other_ssh_key):
    st.upsert({"name": "handy", "public_key": ssh_key, "overdue_hours": 48, "retention": "lang"})
    client, old_fingerprint = ssh.replace_key(st, "handy", "  " + other_ssh_key + "\n")
    assert old_fingerprint == ssh.fingerprint(ssh_key)
    assert client["public_key"] == other_ssh_key and st.get("handy")["public_key"] == other_ssh_key
    assert st.get("handy")["overdue_hours"] == 48 and st.get("handy")["retention"] == "lang"
    with pytest.raises(store.ValidationError, match="bisherige"):
        ssh.replace_key(st, "handy", other_ssh_key.replace(" test", " neuer-kommentar"))
    with pytest.raises(store.ValidationError, match="kein gültiger"):
        ssh.replace_key(st, "handy", "ssh-ed25519 kaputt")
    st.upsert({"name": "laptop", "public_key": ssh_key})
    with pytest.raises(store.ValidationError, match="gehört schon zu „laptop“"):
        ssh.replace_key(st, "handy", ssh_key)
    with pytest.raises(store.ValidationError, match="Token"):
        ssh.replace_key(st, "homeassistant", other_ssh_key)
    with pytest.raises(store.ValidationError, match="gibt es nicht"):
        ssh.replace_key(st, "fehlt", other_ssh_key)


def test_old_records_are_cleaned_on_read(st, ssh_key):
    util.write_json(store.CLIENTS_FILE, [{"name": "a", "public_key": ssh_key, "retention": "client",
                                          "passphrase": "alt"}])
    assert st.clients()[1:] == [{"name": "a", "public_key": ssh_key, "retention": "alle"}]


def test_settings(st):
    s = st.settings()
    assert s["archive_template"] == naming.DEFAULT_TEMPLATE and s["buffer_gib"] == 20
    s = st.set_settings({"client_host": "nas.local", "archive_template": "{clientname}-{now:YYYY-MM-DD}",
                         "check": "daily", "check_data": 1, "buffer_gib": "5"})
    assert s["template_history"] == [naming.DEFAULT_TEMPLATE]
    assert s["check_data"] is True and s["buffer_gib"] == 5
    s = st.set_settings({"archive_template": naming.DEFAULT_TEMPLATE})
    assert s["template_history"] == ["{clientname}-{now:YYYY-MM-DD}"]
    for bad, msg in (({"client_host": "a b"}, "Adresse"), ({"archive_template": "{now}"}, "clientname"),
                     ({"check": "nie"}, "Prüftag"), ({"buffer_gib": "x"}, "ganze Zahl"),
                     ({"buffer_gib": 0}, "1 bis")):
        with pytest.raises(store.ValidationError, match=msg):
            st.set_settings(bad)
    util.write_json(store.SETTINGS_FILE, {"archive_template": naming.OLD_DEFAULT})
    assert st.settings()["archive_template"] == naming.DEFAULT_TEMPLATE


def test_lan_settings_from_0_5_9_move_to_ha_clients(st):
    st.upsert({"name": "pi", "kind": "ha"})
    st.upsert({"name": "garten", "kind": "ha", "allowed_mode": "static", "allowed_from": "10.0.0.9"})
    util.write_json(store.SETTINGS_FILE, {"ha_lan": True, "ha_lan_from": "192.168.178.97, 10.0.0.0/8", "check": "mon"})
    assert _source(st, "ha").migrate_lan_settings() == ["pi"]
    assert st.get("pi")["allowed_from"] == "192.168.178.97,10.0.0.0/8" and st.get("pi")["allowed_mode"] == "range"
    assert st.get("garten")["allowed_from"] == "10.0.0.9", "eigener Filter bleibt"
    assert util.read_json(store.SETTINGS_FILE, {}) == {"check": "mon"}
    assert _source(st, "ha").migrate_lan_settings() == [], "nur einmal"
    assert [str(n) for n in store.lan_networks("192.168.178.97,10.0.0.0/8")] == ["192.168.178.97/32", "10.0.0.0/8"]


def test_lan_settings_without_filter_are_just_dropped(st):
    util.write_json(store.SETTINGS_FILE, {"ha_lan": False})
    assert _source(st, "ha").migrate_lan_settings() == []
    assert "ha_lan" not in util.read_json(store.SETTINGS_FILE, {})


def test_allowed_modes(st, ssh_key):
    assert store.allowed_mode({}) == "any"
    assert store.allowed_mode({"allowed_from": "10.0.0.1"}) == "static"
    assert store.allowed_mode({"allowed_from": "10.0.0.0/8"}) == "range"
    ssh = st.upsert({"name": "laptop", "public_key": ssh_key, "allowed_mode": "range", "allowed_from": "10.8.0.*"})
    assert ssh["allowed_from"] == "10.8.0.*", "SSH darf Muster wie in authorized_keys"
    st.upsert({"name": "pi", "kind": "ha", "allowed_mode": "detected", "allowed_from": "1.2.3.4"})
    assert st.get("pi")["allowed_from"] == "", "erkannt wird erst beim ersten Kontakt"
    assert _source(st, "ha").remember_address("pi", "192.168.1.20") is True
    assert _source(st, "ha").remember_address("pi", "192.168.1.99") is False, "danach fest"
    assert st.upsert({"overdue_hours": 5}, original_name="pi")["allowed_from"] == "192.168.1.20"
    assert st.upsert({"redetect": True}, original_name="pi")["allowed_from"] == ""
    assert "redetect" not in st.get("pi")
    assert _source(st, "ha").remember_address("laptop", "1.1.1.1") is False
    assert st.upsert({"allowed_mode": "any", "allowed_from": "9.9.9.9"}, original_name="pi")["allowed_from"] == ""
    assert st.upsert({"allowed_mode": "static", "allowed_from": " 10.0.0.5 "}, original_name="pi")["allowed_from"] == "10.0.0.5"


def test_display_name(st, ssh_key):
    assert store.display_name(st.get("homeassistant")) == "Dieses Home Assistant"
    c = st.upsert({"name": "laptop", "public_key": ssh_key, "title": "  Martins   Laptop "})
    assert c["title"] == "Martins Laptop" and store.public_view(c)["display_name"] == "Martins Laptop"
    assert store.display_name(st.upsert({"title": ""}, original_name="laptop")) == "laptop"
    assert [c["name"] for c in _source(st, "ha").remote_clients()] == []


def test_mqtt_brokers_default_is_supervisor_with_everything(st):
    brokers = st.settings()["mqtt_brokers"]
    assert brokers == [mqttbrokers.supervisor_broker()]
    assert brokers[0]["data"] == ["disk", "smart", "maintenance", "clients"] and brokers[0]["clients"] is None


def test_mqtt_migration_of_own_broker_from_0_5_8(st):
    util.write_json(store.SETTINGS_FILE, {"mqtt_host": "mq.lan", "mqtt_port": 8883, "mqtt_user": "u",
                                          "mqtt_password": "p", "mqtt_tls": True, "buffer_gib": 7})
    s = st.settings()
    assert not any(k.startswith("mqtt_") and k != "mqtt_brokers" for k in s)
    sup, own = s["mqtt_brokers"]
    assert sup["id"] == "homeassistant" and sup["enabled"] is False
    assert own == {"id": "broker1", "source": "own", "name": "mq.lan", "enabled": True, "host": "mq.lan",
                   "port": 8883, "user": "u", "password": "p", "tls": True,
                   "data": ["disk", "smart", "maintenance", "clients"], "clients": None}
    assert st.settings() == s, "Migration ist bis zum Speichern stabil"
    saved = st.set_settings({"buffer_gib": 8})
    assert "mqtt_host" not in util.read_json(store.SETTINGS_FILE, {}) and saved["mqtt_brokers"] == s["mqtt_brokers"]


def test_mqtt_migration_without_own_broker_keeps_supervisor(st):
    util.write_json(store.SETTINGS_FILE, {"mqtt_host": "", "mqtt_port": 1883, "mqtt_user": "", "mqtt_password": ""})
    assert st.settings()["mqtt_brokers"] == [mqttbrokers.supervisor_broker()]


def test_mqtt_supervisor_broker_cannot_be_removed(st):
    util.write_json(store.SETTINGS_FILE, {"mqtt_brokers": [{**mqttbrokers.supervisor_broker(), "id": "x"}]})
    assert st.settings()["mqtt_brokers"][0]["id"] == "homeassistant"
    s = st.set_settings({"mqtt_brokers": []})
    assert [b["id"] for b in s["mqtt_brokers"]] == ["homeassistant"]


def test_mqtt_several_brokers_with_selection(st):
    s = st.set_settings({"mqtt_brokers": [
        {"id": "homeassistant", "enabled": False, "data": ["clients"], "clients": ["seoka", "seoka", "dev"]},
        {"name": "Haupt-HA", "host": "mq.lan", "port": "1884", "user": "u", "password": "p", "tls": 1,
         "data": ["smart", "disk"]},
        {"host": "10.0.0.2", "data": []},
    ]})
    sup, main_ha, other = s["mqtt_brokers"]
    assert sup["enabled"] is False and sup["data"] == ["clients"] and sup["clients"] == ["dev", "seoka"]
    assert sup["name"] == "Home Assistant (dieser Host)"
    assert main_ha["data"] == ["disk", "smart"] and main_ha["port"] == 1884 and main_ha["tls"] is True
    assert main_ha["password"] == "p" and main_ha["clients"] is None and main_ha["enabled"] is True
    assert other["name"] == "10.0.0.2" and other["data"] == [] and other["id"] != main_ha["id"]
    view = store.public_settings(s)["mqtt_brokers"]
    assert all("password" not in b for b in view) and view[1]["password_set"] is True
    assert view[2]["password_set"] is False
    s = st.set_settings({"mqtt_brokers": [{**view[1], "password": ""}, {**view[2], "user": "x", "password": ""}]})
    assert s["mqtt_brokers"][1]["password"] == "p", "leeres Passwort lässt das alte stehen"
    assert s["mqtt_brokers"][2]["password"] == "" and s["mqtt_brokers"][2]["user"] == "x"
    s = st.set_settings({"mqtt_brokers": [{**view[1], "user": ""}]})
    assert s["mqtt_brokers"][1]["password"] == "", "ohne Benutzer kein Passwort"
    assert st.set_settings({"buffer_gib": 3})["mqtt_brokers"] == s["mqtt_brokers"], "ohne Liste bleibt alles"


@pytest.mark.parametrize("brokers, msg", [
    ("x", "Liste"),
    (["x"], "ungültig"),
    ([{"host": ""}], "Adresse"),
    ([{"host": "a b"}], "Hostname"),
    ([{"host": "mq", "port": "x"}], "Zahl"),
    ([{"host": "mq", "port": 70000}], "65535"),
    ([{"host": "mq", "name": "n" * 41}], "40"),
    ([{"host": "mq", "data": ["alles"]}], "Datengruppe"),
    ([{"host": "mq", "data": "disk"}], "Datengruppe"),
    ([{"host": "mq", "clients": "seoka"}], "Liste von Namen"),
    ([{"host": "mq", "clients": ["Gross"]}], "Liste von Namen"),
    ([{"host": "MQ"}, {"host": "mq", "port": 1883}], "doppelt"),
    ([{"host": f"mq{i}"} for i in range(11)], "höchstens"),
])
def test_mqtt_broker_validation(st, brokers, msg):
    with pytest.raises(store.ValidationError, match=msg):
        st.set_settings({"mqtt_brokers": brokers})


def test_authorized_keys(st, ssh_key):
    c = st.upsert({"name": "seoka", "public_key": ssh_key, "allowed_from": "10.0.0.1"})
    ssh.write_authorized_keys([c], mounted=True)
    line = open(ssh.AUTH_FILE).read()
    assert line.startswith('restrict,command="/usr/local/bin/borgsrv-serve --client seoka",from="10.0.0.1" ')
    assert oct(os.stat(ssh.AUTH_FILE).st_mode & 0o777) == "0o644"
    ssh.write_authorized_keys([c], mounted=False)
    assert open(ssh.AUTH_FILE).read() == ""


def test_ha_clients(st, ssh_key):
    local = st.clients()[0]
    assert local["name"] == "homeassistant" and local["kind"] == "ha" and local["overdue_hours"] == 0
    assert _source(st, "ha").client_names() == ["homeassistant"] and not [c for c in st.clients() if ssh.is_ssh(c)]
    with pytest.raises(store.ValidationError, match="schon"):
        st.upsert({"name": "homeassistant", "kind": "ha"})
    with pytest.raises(store.ValidationError, match="Art"):
        st.upsert({"name": "x", "kind": "ftp"})
    with pytest.raises(store.ValidationError, match="Adressbereich"):
        st.upsert({"name": "pi", "kind": "ha", "allowed_from": "*.lan"})

    pi = st.upsert({"name": "pi", "kind": "ha", "public_key": "egal", "retention": "standard", "token_hash": "x",
                    "allowed_from": "192.168.1.0/24"})
    assert pi["kind"] == "ha" and "public_key" not in pi and "token_hash" not in pi
    assert store.keep_rules(pi) == {"daily": 7, "weekly": 4, "monthly": 12}, "die App regelt die Aufbewahrung"
    assert store.keep_rules(st.get("homeassistant")) == {}, "eigenes HA behält anfangs alles"
    assert [c["name"] for c in _source(st, "ha").remote_clients()] == ["pi"]
    token = _source(st, "ha").new_token("pi")
    assert _source(st, "ha").client_for_token(token)["name"] == "pi"
    assert _source(st, "ha").client_for_token("falsch") is None and _source(st, "ha").client_for_token("") is None
    assert token not in open(store.CLIENTS_FILE).read(), "nur der Hash wird gespeichert"
    renewed = _source(st, "ha").new_token("pi")
    assert _source(st, "ha").client_for_token(token) is None and _source(st, "ha").client_for_token(renewed)["name"] == "pi"
    assert st.upsert({"overdue_hours": 30}, original_name="pi")["token_hash"] == store.hash_token(renewed)

    with pytest.raises(store.ValidationError, match="Erkennung"):
        _source(st, "ha").new_token("homeassistant")
    st.upsert({"name": "seoka", "public_key": ssh_key})
    with pytest.raises(store.ValidationError, match="kein Home-Assistant"):
        _source(st, "ha").new_token("seoka")
    assert st.upsert({"overdue_hours": 48}, original_name="homeassistant")["overdue_hours"] == 48
    assert [c["name"] for c in util.read_json(store.CLIENTS_FILE, [])] == ["homeassistant", "pi", "seoka"]
    with pytest.raises(store.ValidationError, match="immer"):
        st.delete("homeassistant")

    view = store.public_view(st.get("pi"))
    assert view["kind"] == "ha" and view["has_token"] and not view["local"] and "token_hash" not in view
    assert store.public_view(st.get("homeassistant"))["local"] is True
    assert store.public_view(st.get("seoka"))["kind"] == "ssh"
    ssh.write_authorized_keys(st.clients(), True)
    keys = open(ssh.AUTH_FILE).read()
    assert "--client seoka" in keys and "--client pi" not in keys and "--client homeassistant" not in keys


def test_retention_text():
    custom = {"retention": "custom", "keep": {"daily": 7, "weekly": 52, "yearly": 4}}
    assert store.retention_text(custom) == "7 Tage, 52 Wochen, 4 Jahre"
    assert store.retention_text({"retention": "custom", "keep": {"hourly": 1, "monthly": 1}, "keep_within": "48H"}) == \
        "alles der letzten 48 Stunden, 1 Stunde, 1 Monat"
    assert store.retention_text({"retention": "custom", "keep": {}, "keep_within": "1y"}) == "alles der letzten 1 Jahr"
    assert store.retention_text({"retention": "standard"}) == "Standard: 7 Tage, 4 Wochen, 12 Monate"
    assert store.retention_text({"retention": "alle"}) == "Alles behalten"
    assert store.retention_text({"retention": "alle", "keep_within": "3m"}) == "alles der letzten 3 Monate", "prune löscht dann Älteres"
    assert store.retention_text({"retention": "custom", "keep": {}}) == "Eigene Regeln"
    assert store.retention_text({"kind": "ha", "retention": "alle"}) == "Alles behalten"
    assert store.public_view({**custom, "name": "x", "public_key": "ssh-ed25519 AAAA"})["retention_text"] == \
        "7 Tage, 52 Wochen, 4 Jahre"


def test_key_since_follows_key_changes(st, ssh_key, other_ssh_key, monkeypatch):
    ticks = iter(range(1000))
    monkeypatch.setattr(store.util, "iso", lambda _t: f"t{next(ticks):04d}")
    st.upsert({"name": "handy", "public_key": ssh_key})
    first = st.get("handy")["key_since"]
    st.upsert({"name": "handy", "public_key": ssh_key + " anderer-kommentar", "overdue_hours": 12}, original_name="handy")
    assert st.get("handy")["key_since"] == first
    ssh.replace_key(st, "handy", other_ssh_key)
    replaced = st.get("handy")["key_since"]
    assert replaced != first
    assert store.public_view(st.get("handy"))["key_since"] == replaced


def test_key_since_falls_back_to_created_at(ssh_key):
    old = {"name": "alt", "public_key": ssh_key, "created_at": "2025-05-05T05:05:05+02:00"}
    assert store.public_view(old)["key_since"] == old["created_at"]


def _source(st, kind):
    return sources.Sources(core.Core(st)).get(kind)



def test_overview_layout_follows_clients_and_groups(st, ssh_key):
    st.upsert({"name": "seoka", "public_key": ssh_key})
    assert st.overview_layout() == {"groups": None, "assign": {}, "order": []}
    st.set_overview_layout({"order": ["seoka", "weg", "seoka", "homeassistant"],
                            "assign": {"seoka": ["art-ssh", "rest", "art-ssh", "art-ha"], "weg": "art-ssh", "homeassistant": "g-nix"}})
    assert st.overview_layout() == {"groups": None, "assign": {"seoka": ["art-ssh", "art-ha"]}, "order": ["seoka", "homeassistant"]}
    haus = {"id": "g-haus", "name": " Haus ", "match": "all", "rules": [{"field": "name", "op": "contains", "value": " sEo "}]}
    saved = st.set_overview_layout({"groups": [haus], "assign": {"seoka": "g-haus"}})
    assert saved["groups"] == [{"id": "g-haus", "name": "Haus", "sort": "manual", "folded": False,
                                "when": {"join": "and", "items": [{"field": "name", "op": "contains", "value": "sEo"}]}}]
    assert saved["assign"] == {"seoka": ["g-haus"]}
    st.set_settings({"buffer_gib": 3})
    assert st.overview_layout()["groups"][0]["name"] == "Haus"
    st.delete("seoka")
    assert st.overview_layout()["assign"] == {} and st.overview_layout()["order"] == ["homeassistant"]
    assert st.set_overview_layout({"groups": None})["groups"] is None


SHELLY = {"field": "kind", "op": "is", "value": "shelly"}
PROBLEM = {"field": "state", "op": "not", "value": "ok"}
GOOD_GROUP = {"id": "g-1", "name": "Haus", "sort": "state", "folded": True,
              "when": {"join": "and", "items": [SHELLY, {"join": "or", "items": [PROBLEM, {"join": "and", "items": []}]}]}}


def when(*items, join="or"):
    return {**GOOD_GROUP, "when": {"join": join, "items": list(items)}}


def nested(depth):
    cond = {"join": "or", "items": [SHELLY]}
    for _ in range(depth - 1):
        cond = {"join": "and", "items": [cond]}
    return {**GOOD_GROUP, "when": cond}


@pytest.mark.parametrize("data", [
    [], {"order": "seoka"}, {"order": [1]}, {"order": ["x"] * 501}, {"assign": []}, {"assign": {"a": 1}}, {"assign": {"a": [1]}},
    {"assign": {"a": ["g"] * 51}},
    {"groups": "x"}, {"groups": ["x"]}, {"groups": [GOOD_GROUP] * 2}, {"groups": [{**GOOD_GROUP, "id": "Gross"}]},
    {"groups": [{**GOOD_GROUP, "id": "rest"}]}, {"groups": [{**GOOD_GROUP, "name": " "}]},
    {"groups": [{**GOOD_GROUP, "name": "x" * 41}]}, {"groups": [{**GOOD_GROUP, "sort": "zufall"}]},
    {"groups": [{**GOOD_GROUP, "when": "x"}]}, {"groups": [when(join="xor")]}, {"groups": [{**GOOD_GROUP, "when": {"join": "or"}}]},
    {"groups": [when(*[SHELLY] * 21)]}, {"groups": [when(*[{"join": "or", "items": [SHELLY] * 11}] * 2)]},
    {"groups": [nested(4)]}, {"groups": [when("x")]},
    {"groups": [when({"field": "kind", "op": "contains", "value": "ssh"})]},
    {"groups": [when({"field": "state", "op": "not_contains", "value": "ok"})]},
    {"groups": [when({"field": "name", "op": "regex", "value": "shelly-("})]},
    {"groups": [when({"field": "farbe", "op": "is", "value": "rot"})]},
    {"groups": [when({"field": "kind", "op": "is", "value": "toaster"})]},
    {"groups": [when({"field": "state", "op": "is", "value": "müde"})]},
    {"groups": [when({"field": "name", "op": "is", "value": ""})]},
    {"groups": [when({"field": "name", "op": "is", "value": "x" * 65})]},
])
def test_overview_layout_rejects_nonsense(st, data):
    with pytest.raises(store.ValidationError, match="Gruppen der Übersicht"):
        st.set_overview_layout(data)


def test_overview_layout_accepts_regex(st):
    rule = {"field": "name", "op": "regex", "value": "^shelly-(flur|bad)$"}
    assert st.set_overview_layout({"groups": [when(rule)]})["groups"][0]["when"]["items"] == [rule]


def test_overview_layout_accepts_nested_conditions(st):
    assert st.set_overview_layout({"groups": [GOOD_GROUP, {**nested(3), "id": "g-2"}]})["groups"] == \
        [GOOD_GROUP, {**nested(3), "id": "g-2"}]


def test_overview_layout_reads_groups_of_0_6_1_develop(st):
    old = {"id": "g-1", "name": "Alt", "match": "any", "sort": "manual", "folded": False, "rules": [SHELLY]}
    util.write_json(store.SETTINGS_FILE, {"overview_layout": {"groups": [old, "kaputt"]}})
    assert st.overview_layout()["groups"] == [{"id": "g-1", "name": "Alt", "sort": "manual", "folded": False,
                                               "when": {"join": "or", "items": [SHELLY]}}]
