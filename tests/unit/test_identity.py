# SPDX-License-Identifier: GPL-3.0-or-later
"""Identität auf der Platte: Umstecken an einen anderen Host, zurück und Konflikte."""

import os
import shutil
import stat

import pytest
from borgsrv import identity, store, util


def _install(name, key_body="AAAA"):
    os.makedirs(os.path.join(util.DATA_DIR, "ssh"), exist_ok=True)
    for k in ("ed25519", "rsa"):
        with open(os.path.join(util.DATA_DIR, "ssh", f"ssh_host_{k}_key"), "w") as f:
            f.write(f"privat-{name}-{k}\n")
        with open(os.path.join(util.DATA_DIR, "ssh", f"ssh_host_{k}_key.pub"), "w") as f:
            f.write(f"ssh-{k} {key_body}{name} root@{name}\n")
    util.write_json(store.CLIENTS_FILE, [{"name": name, "public_key": "ssh-ed25519 X"}])
    util.write_json(store.SETTINGS_FILE, {"buffer_gib": 7})
    util.write_json(os.path.join(util.DATA_DIR, "ha_agent_token"), {"token": f"t-{name}"})


def _wipe_data():
    shutil.rmtree(util.DATA_DIR)
    os.makedirs(util.DATA_DIR)


def _clients():
    return [c["name"] for c in util.read_json(store.CLIENTS_FILE, [])]


@pytest.fixture(autouse=True)
def _reset():
    identity._state.update(conflict=None, last=None)
    yield
    identity._state.update(conflict=None, last=None)


def test_without_disk_nothing_happens(monkeypatch):
    monkeypatch.setattr(util, "is_mounted", lambda: False)
    assert identity.sync() is None
    assert identity.save() is False
    assert identity.status() == {"on_disk": False, "conflict": None, "last": None}


def test_first_start_writes_disk_copy(mounted):
    _install("alt")
    assert identity.sync() == "saved"
    d = identity.disk_dir()
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(os.path.join(d, "ssh", "ssh_host_ed25519_key")).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.join(d, "ssh", "ssh_host_ed25519_key.pub")).st_mode) == 0o644
    assert util.read_json(os.path.join(d, "clients.json"), None)[0]["name"] == "alt"
    assert identity.status()["on_disk"] is True
    assert identity.sync() == "same"


def test_move_to_new_host_and_back(mounted):
    _install("alt")
    identity.sync()
    old_host_data = os.path.join(util.DATA_DIR + "-alt")
    shutil.copytree(util.DATA_DIR, old_host_data)
    _start_new_host_with_only_fresh_host_keys()
    assert identity.sync() == "restored"
    assert _clients() == ["alt"]
    with open(os.path.join(util.DATA_DIR, "ssh", "ssh_host_ed25519_key.pub")) as f:
        assert "AAAAalt" in f.read()
    assert util.read_json(os.path.join(util.DATA_DIR, "ha_agent_token"), None)["token"] == "t-alt"

    util.write_json(store.CLIENTS_FILE, [{"name": "alt"}, {"name": "pi"}])
    assert identity.save() is True, "Änderung auf dem neuen Host landet auf der Platte"
    _return_to_host(old_host_data)
    assert identity.sync() == "restored", "unverändertes /data des alten Hosts: Platte gewinnt"
    assert _clients() == ["alt", "pi"]


def _start_new_host_with_only_fresh_host_keys():
    _wipe_data()
    os.makedirs(os.path.join(util.DATA_DIR, "ssh"))
    with open(os.path.join(util.DATA_DIR, "ssh", "ssh_host_ed25519_key.pub"), "w") as f:
        f.write("ssh-ed25519 NEU root@pi\n")


def _return_to_host(host_data):
    shutil.rmtree(util.DATA_DIR)
    shutil.copytree(host_data, util.DATA_DIR)
    shutil.rmtree(host_data)


def test_changes_during_first_start_are_not_undone(mounted):
    first_start_without_clients_or_settings = os.path.join(util.DATA_DIR, "ha_agent_token")
    util.write_json(first_start_without_clients_or_settings, {"token": "t"})
    assert identity.sync() == "saved"
    util.write_json(os.path.join(util.DATA_DIR, "ha_backup_keys.json"), {"homeassistant": [{"key": "k"}]})
    assert identity.sync() == "saved"
    assert util.read_json(os.path.join(util.DATA_DIR, "ha_backup_keys.json"), None)
    assert util.read_json(os.path.join(identity.disk_dir(), "ha_backup_keys.json"), None)


def test_disk_stale_is_updated(mounted):
    _install("alt")
    identity.sync()
    changed_while_disk_was_missing = [{"name": "neu"}]
    util.write_json(store.CLIENTS_FILE, changed_while_disk_was_missing)
    assert identity.sync() == "saved"
    assert util.read_json(os.path.join(identity.disk_dir(), "clients.json"), None) == [{"name": "neu"}]


def test_conflict_needs_a_decision(mounted):
    _install("a")
    identity.sync()
    host_a_data = util.DATA_DIR + "-a"
    shutil.copytree(util.DATA_DIR, host_a_data)
    shutil.rmtree(identity.disk_dir())
    _wipe_data()
    _install("b", key_body="BBBB")
    identity.sync()
    _return_to_host(host_a_data)
    util.write_json(store.CLIENTS_FILE, [{"name": "a"}, {"name": "a2"}])
    assert identity.sync() == "conflict"
    c = identity.status()["conflict"]
    assert c["disk"]["clients"] == ["b"] and c["data"]["clients"] == ["a", "a2"]
    assert c["disk"]["host_key"].endswith("BBBBb") and c["disk"]["saved_at"]
    assert identity.save() is False, "nichts überschreiben, solange der Konflikt offen ist"
    assert util.read_json(os.path.join(identity.disk_dir(), "clients.json"), None)[0]["name"] == "b"
    assert identity.save(force=True) is True
    assert identity.status()["conflict"] is None
    assert identity.sync() == "same"


def test_removed_file_is_removed_on_copy(mounted):
    _install("alt")
    identity.sync()
    os.unlink(os.path.join(util.DATA_DIR, "ha_agent_token"))
    identity.save()
    assert not os.path.exists(os.path.join(identity.disk_dir(), "ha_agent_token"))


def test_store_changes_are_mirrored(mounted, ssh_key):
    st = store.Store()
    st.upsert({"name": "c1", "public_key": ssh_key})
    assert [c["name"] for c in util.read_json(os.path.join(identity.disk_dir(), "clients.json"), None)] == [
        "homeassistant", "c1"]
    st.set_settings({"buffer_gib": 9})
    assert util.read_json(os.path.join(identity.disk_dir(), "settings.json"), None)["buffer_gib"] == 9
    st.delete("c1")
    assert [c["name"] for c in util.read_json(os.path.join(identity.disk_dir(), "clients.json"), None)] == [
        "homeassistant"]


def test_mirror_errors_are_only_logged(mounted, monkeypatch, caplog):
    monkeypatch.setattr(identity, "save", lambda: (_ for _ in ()).throw(OSError("voll")))
    store.mirror()
    assert "nicht aktualisiert" in caplog.text


def test_summary_tolerates_broken_files(mounted):
    os.makedirs(identity.disk_dir())
    with open(os.path.join(identity.disk_dir(), "clients.json"), "w") as f:
        f.write("kaputt")
    with open(os.path.join(identity.disk_dir(), identity.META), "w") as f:
        f.write("kaputt")
    s = identity._summary_for_ui(identity.disk_dir())
    assert s == {"clients": [], "host_key": "", "saved_at": None, "host": None}
