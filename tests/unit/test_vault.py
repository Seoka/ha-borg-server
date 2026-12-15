# SPDX-License-Identifier: GPL-3.0-or-later
"""Tresor keys.kdbx: KeePass-Datei, Hauptschlüssel außerhalb der HA-Backups, Umstellung alter Klartext-Dateien."""

import json
import os
import stat
import threading

import pykeepass
import pytest
from borgsrv import mqttbrokers, store, util, vault
from borgsrv.sources.shelly import shellybackup
from conftest import reset_vault


def _restart_app():
    reset_vault()
    return vault.prepare()


def _key_text():
    with open(vault.KEY_FILE, encoding="utf-8") as f:
        return f.read()


def test_new_vault_is_a_real_keepass_file():
    assert vault.is_open() and os.path.exists(vault.DB_FILE)
    assert stat.S_IMODE(os.stat(vault.DB_FILE).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(vault.KEY_FILE).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(vault.KEY_DIR).st_mode) == 0o700
    vault.write("ha_agent_token", b'{"token": "geheim"}')
    with open(vault.DB_FILE, "rb") as f:
        raw = f.read()
    assert raw.startswith(bytes.fromhex("03d9a29a67fb4bb5")) and b"geheim" not in raw
    db = pykeepass.PyKeePass(vault.DB_FILE, keyfile=vault.KEY_FILE)
    assert db.version == (4, 0) and db.encryption_algorithm == "aes256" and db.kdf_algorithm == "argon2id"
    entry = db.find_entries(title="Token des Backup-Speicherorts", first=True)
    assert entry.group.name == "Home Assistant" and entry.get_custom_property(vault.PATH_FIELD) == "ha_agent_token"
    assert entry.attachments[0].filename == "ha_agent_token" and entry.attachments[0].data == b'{"token": "geheim"}'


def test_secrets_survive_a_restart_and_reach_the_runtime_dir():
    vault.write_json("mqtt_passwords.json", {"b1": "p"})
    vault.write("ssh/ssh_host_rsa_key", b"privat")
    assert _restart_app() == vault.OPEN
    assert vault.read_json("mqtt_passwords.json", {}) == {"b1": "p"}
    path = vault.runtime_path("ssh/ssh_host_rsa_key")
    with open(path, "rb") as f:
        assert f.read() == b"privat"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(vault.SECRETS_DIR).st_mode) == 0o711
    vault.write("ssh/ssh_host_rsa_key", None)
    assert vault.read("ssh/ssh_host_rsa_key") is None and not os.path.exists(path)
    vault.write("ssh/ssh_host_rsa_key", None)
    assert vault.status()["entries"] == ["Passwörter der Broker"]


def test_unchanged_secret_does_not_rewrite_the_file():
    changes = []
    vault.on_change(lambda: changes.append(1))
    vault.write("ha_agent_token", b"a")
    before = os.stat(vault.DB_FILE).st_mtime_ns
    vault.write("ha_agent_token", b"a")
    assert os.stat(vault.DB_FILE).st_mtime_ns == before and changes == [1]


def test_unknown_secret_and_broken_json():
    with pytest.raises(ValueError):
        vault.write("irgendwas", b"x")
    vault.write("ha_agent_token", b"kein json")
    assert vault.read_json("ha_agent_token", {"d": 1}) == {"d": 1}


def test_missing_master_key_locks_until_it_is_entered():
    vault.write("ha_agent_token", b"t")
    text = _key_text()
    shown = vault.master_key()
    os.unlink(vault.KEY_FILE)
    assert _restart_app() == vault.LOCKED
    assert vault.read("ha_agent_token") is None and vault.read_json("ha_agent_token", 5) == 5
    with pytest.raises(vault.Locked):
        vault.write("ha_agent_token", b"neu")
    with pytest.raises(vault.Locked):
        vault.master_key()
    stop = threading.Event()
    assert vault.wait_open(stop, timeout=0.01) is False
    with pytest.raises(vault.InvalidKey):
        vault.unlock("0" * 64)
    assert not vault.is_open() and not os.path.exists(vault.KEY_FILE)
    vault.unlock(shown["key"].lower())
    assert vault.is_open() and vault.read("ha_agent_token") == b"t" and _key_text() == text
    assert vault.wait_open(stop) is True
    with pytest.raises(vault.InvalidKey):
        vault.unlock(shown["key"])


def test_key_file_from_keepass_works_too():
    shown = vault.master_key()
    assert shown["file"] == _key_text() and shown["file_name"].endswith(".keyx")
    assert len(shown["key"].replace(" ", "")) == 64
    os.unlink(vault.KEY_FILE)
    _restart_app()
    vault.unlock(shown["file"])
    assert vault.is_open()


def test_wrong_stored_key_locks():
    with open(vault.KEY_FILE, "w") as f:
        f.write(vault.key_file_text(b"\1" * 32))
    assert _restart_app() == vault.WRONG_KEY
    assert vault.status()["status"] == "wrong_key"


def test_broken_key_file_counts_as_missing():
    with open(vault.KEY_FILE, "w") as f:
        f.write("Unsinn")
    assert _restart_app() == vault.LOCKED


@pytest.mark.parametrize("text, message", [
    ("", "64 Zeichen"),
    ("xyz", "64 Zeichen"),
    ("<KeyFile><Meta/></KeyFile>", "keinen Schlüssel"),
    ("<KeyFile><Key><Data>12</Data></Key></KeyFile>", "unbekanntes Format"),
    ('<KeyFile><Key><Data Hash="00000000">' + "AB" * 32 + "</Data></Key></KeyFile>", "beschädigt"),
])
def test_unusable_keys_are_explained(text, message):
    with pytest.raises(vault.InvalidKey, match=message):
        vault.parse_key(text)


def test_start_over_keeps_the_old_file_aside():
    vault.write("ha_agent_token", b"alt")
    with pytest.raises(vault.InvalidKey):
        vault.start_over()
    os.unlink(vault.KEY_FILE)
    _restart_app()
    vault.start_over()
    assert vault.is_open() and vault.read("ha_agent_token") is None
    assert os.path.exists(vault.DB_FILE + ".alt")


def test_reload_and_unlock_need_a_file():
    os.unlink(vault.KEY_FILE)
    os.unlink(vault.DB_FILE)
    reset_vault()
    with pytest.raises(vault.InvalidKey, match="keine keys.kdbx"):
        vault.unlock("A" * 64)
    assert vault.reload() == vault.OPEN, "ohne Datei entsteht ein neuer Tresor"


def test_plain_secrets_of_old_versions_move_into_the_vault():
    os.unlink(vault.DB_FILE)
    reset_vault()
    for rel, data in (("ssh/ssh_host_ed25519_key", b"ed"), ("ha_agent_token", b'{"token": "t"}'),
                      ("syncthing/key.pem", b"pem")):
        os.makedirs(os.path.dirname(os.path.join(util.DATA_DIR, rel)), exist_ok=True)
        with open(os.path.join(util.DATA_DIR, rel), "wb") as f:
            f.write(data)
    changes = []
    vault.on_change(lambda: changes.append(1))
    assert vault.prepare() == vault.OPEN
    assert vault.read("ssh/ssh_host_ed25519_key") == b"ed" and vault.read("syncthing/key.pem") == b"pem"
    assert not any(os.path.exists(os.path.join(util.DATA_DIR, rel)) for rel in vault.LEGACY_FILES)
    assert changes


def test_wait_open_stops_with_the_app():
    stop = threading.Event()
    stop.set()
    os.unlink(vault.KEY_FILE)
    _restart_app()
    assert vault.wait_open(stop) is False


def test_mqtt_passwords_live_in_the_vault_not_in_settings():
    st = store.Store()
    s = st.set_settings({"mqtt_brokers": [{"host": "mq.lan", "user": "u", "password": "geheim"}]})
    own = s["mqtt_brokers"][1]
    assert own["password"] == "geheim"
    with open(store.SETTINGS_FILE) as f:
        assert "geheim" not in f.read()
    assert vault.read_json(store.MQTT_SECRET, {}) == {own["id"]: "geheim"}
    assert st.settings()["mqtt_brokers"][1]["password"] == "geheim"
    assert st.move_secrets_to_vault() is False


def test_mqtt_passwords_of_old_versions_move_into_the_vault():
    old = {"mqtt_brokers": [mqttbrokers.supervisor_broker(),
                            {"id": "b1", "source": "own", "name": "x", "enabled": True, "host": "mq", "port": 1883,
                             "user": "u", "password": "alt", "tls": False, "data": [], "clients": None}]}
    util.write_json(store.SETTINGS_FILE, old)
    st = store.Store()
    assert st.move_secrets_to_vault() is True
    assert "alt" not in json.dumps(util.read_json(store.SETTINGS_FILE, {}))
    assert st.settings()["mqtt_brokers"][1]["password"] == "alt"


def test_shelly_one_time_keys_live_in_the_vault():
    shellybackup._remember_key("s1", "k1")
    assert vault.read_json(shellybackup.KEYS_SECRET, {}) == {"s1": "k1"}
    assert shellybackup._pending_key("s1", {}) == "k1"
    assert shellybackup._pending_key("s2", {"key": "aus alter Version"}) == "aus alter Version"
    shellybackup._remember_key("s2", None)
    shellybackup._remember_key("s1", None)
    assert vault.read_json(shellybackup.KEYS_SECRET, None) == {}
