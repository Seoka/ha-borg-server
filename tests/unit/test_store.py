# SPDX-License-Identifier: GPL-3.0-or-later
import os

import pytest
from borgsrv import naming, store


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
    ({"name": "ok", "allowed_from": "evil\"host"}, "Adressen"),
])
def test_validate_rejects(ssh_key, data, msg):
    data = {"public_key": ssh_key, **data}
    with pytest.raises(store.ValidationError, match=msg):
        store.validate(data)


def test_key_regex_alone_is_not_enough():
    assert not store._is_valid_public_key("ssh-ed25519 AAAAnichtbase64fürssh")
    assert store.fingerprint("kein key") == ""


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
    client, old_fingerprint = st.replace_key("handy", "  " + other_ssh_key + "\n")
    assert old_fingerprint == store.fingerprint(ssh_key)
    assert client["public_key"] == other_ssh_key and st.get("handy")["public_key"] == other_ssh_key
    assert st.get("handy")["overdue_hours"] == 48 and st.get("handy")["retention"] == "lang"
    with pytest.raises(store.ValidationError, match="bisherige"):
        st.replace_key("handy", other_ssh_key.replace(" test", " neuer-kommentar"))
    with pytest.raises(store.ValidationError, match="kein gültiger"):
        st.replace_key("handy", "ssh-ed25519 kaputt")
    st.upsert({"name": "laptop", "public_key": ssh_key})
    with pytest.raises(store.ValidationError, match="gehört schon zu „laptop“"):
        st.replace_key("handy", ssh_key)
    with pytest.raises(store.ValidationError, match="Token"):
        st.replace_key("homeassistant", other_ssh_key)
    with pytest.raises(store.ValidationError, match="gibt es nicht"):
        st.replace_key("fehlt", other_ssh_key)


def test_old_records_are_cleaned_on_read(st, ssh_key):
    from borgsrv import util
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
    from borgsrv import util
    util.write_json(store.SETTINGS_FILE, {"archive_template": naming.OLD_DEFAULT})
    assert st.settings()["archive_template"] == naming.DEFAULT_TEMPLATE


def test_network_settings(st):
    s = st.set_settings({"ha_lan": 1, "ha_lan_from": "192.168.178.97, 10.0.0.0/8", "mqtt_host": "mq.lan",
                         "mqtt_port": "1884", "mqtt_user": "u", "mqtt_password": "p", "mqtt_tls": 1})
    assert s["ha_lan"] is True and s["ha_lan_from"] == "192.168.178.97,10.0.0.0/8"
    assert [str(n) for n in store.lan_networks(s["ha_lan_from"])] == ["192.168.178.97/32", "10.0.0.0/8"]
    assert store.mqtt_config(s) == {"host": "mq.lan", "port": 1884, "username": "u", "password": "p", "ssl": True}
    s = st.set_settings({"mqtt_password": ""})
    assert s["mqtt_password"] == "p", "leeres Passwort lässt das alte stehen"
    v = store.public_settings(s)
    assert "mqtt_password" not in v and v["mqtt_password_set"] is True
    s = st.set_settings({"mqtt_user": ""})
    assert s["mqtt_password"] == "", "ohne Benutzer kein Passwort"
    assert store.public_settings(s)["mqtt_password_set"] is False
    s = st.set_settings({"mqtt_host": ""})
    assert store.mqtt_config(s) is None
    for bad, msg in (({"ha_lan_from": "192.168.1.300"}, "LAN"), ({"mqtt_host": "a b"}, "Broker"),
                     ({"mqtt_port": "x"}, "Zahl"), ({"mqtt_port": 70000}, "65535")):
        with pytest.raises(store.ValidationError, match=msg):
            st.set_settings(bad)


def test_authorized_keys(st, ssh_key):
    c = st.upsert({"name": "seoka", "public_key": ssh_key, "allowed_from": "10.0.0.1"})
    store.write_authorized_keys([c], mounted=True)
    line = open(store.AUTH_FILE).read()
    assert line.startswith('restrict,command="/usr/local/bin/borgsrv-serve --client seoka",from="10.0.0.1" ')
    assert oct(os.stat(store.AUTH_FILE).st_mode & 0o777) == "0o644"
    store.write_authorized_keys([c], mounted=False)
    assert open(store.AUTH_FILE).read() == ""


def test_ha_clients(st, ssh_key):
    from borgsrv import util
    local = st.clients()[0]
    assert local["name"] == "homeassistant" and store.is_ha(local) and local["overdue_hours"] == 0
    assert st.ha_client_names() == ["homeassistant"] and st.ssh_clients() == []
    with pytest.raises(store.ValidationError, match="schon"):
        st.upsert({"name": "homeassistant", "kind": "ha"})
    with pytest.raises(store.ValidationError, match="Art"):
        st.upsert({"name": "x", "kind": "ftp"})
    with pytest.raises(store.ValidationError, match="Adressen"):
        st.upsert({"name": "pi", "kind": "ha", "allowed_from": "*.lan"})

    pi = st.upsert({"name": "pi", "kind": "ha", "public_key": "egal", "retention": "standard", "token_hash": "x",
                    "allowed_from": "192.168.1.0/24"})
    assert pi["kind"] == "ha" and pi["retention"] == "alle" and "public_key" not in pi and "token_hash" not in pi
    assert store.keep_rules(pi) == {}
    token = st.new_ha_token("pi")
    assert st.ha_client_for_token(token)["name"] == "pi"
    assert st.ha_client_for_token("falsch") is None and st.ha_client_for_token("") is None
    assert token not in open(store.CLIENTS_FILE).read(), "nur der Hash wird gespeichert"
    renewed = st.new_ha_token("pi")
    assert st.ha_client_for_token(token) is None and st.ha_client_for_token(renewed)["name"] == "pi"
    assert st.upsert({"overdue_hours": 30}, original_name="pi")["token_hash"] == store.hash_token(renewed)

    with pytest.raises(store.ValidationError, match="Erkennung"):
        st.new_ha_token("homeassistant")
    st.upsert({"name": "seoka", "public_key": ssh_key})
    with pytest.raises(store.ValidationError, match="kein Home-Assistant"):
        st.new_ha_token("seoka")
    assert st.upsert({"overdue_hours": 48}, original_name="homeassistant")["overdue_hours"] == 48
    assert [c["name"] for c in util.read_json(store.CLIENTS_FILE, [])] == ["homeassistant", "pi", "seoka"]
    with pytest.raises(store.ValidationError, match="immer"):
        st.delete("homeassistant")

    view = store.public_view(st.get("pi"))
    assert view["kind"] == "ha" and view["has_token"] and not view["local"] and "token_hash" not in view
    assert store.public_view(st.get("homeassistant"))["local"] is True
    assert store.public_view(st.get("seoka"))["kind"] == "ssh"
    store.write_authorized_keys(st.clients(), True)
    keys = open(store.AUTH_FILE).read()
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
    assert store.retention_text({"kind": "ha"}) == "regelt Home Assistant"
    assert store.public_view({**custom, "name": "x", "public_key": "ssh-ed25519 AAAA"})["retention_text"] == \
        "7 Tage, 52 Wochen, 4 Jahre"
