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
    assert st.clients() == []
    with pytest.raises(store.ValidationError):
        st.delete("seoka")


def test_old_records_are_cleaned_on_read(st, ssh_key):
    from borgsrv import util
    util.write_json(store.CLIENTS_FILE, [{"name": "a", "public_key": ssh_key, "retention": "client",
                                          "passphrase": "alt"}])
    assert st.clients() == [{"name": "a", "public_key": ssh_key, "retention": "alle"}]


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
    s = st.set_settings({"mqtt_password": ""})              # leer = unverändert
    assert s["mqtt_password"] == "p"
    v = store.public_settings(s)
    assert "mqtt_password" not in v and v["mqtt_password_set"] is True
    s = st.set_settings({"mqtt_user": ""})                  # ohne Benutzer kein Passwort
    assert s["mqtt_password"] == "" and store.public_settings(s)["mqtt_password_set"] is False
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
