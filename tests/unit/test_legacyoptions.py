# SPDX-License-Identifier: GPL-3.0-or-later
import pytest
from borgsrv import legacyoptions, store
from borgsrv.sources import ssh

CURRENT = {"disk": "/dev/disk/by-id/ata-X", "hdd_idle_minutes": 0, "maintenance_time": "05:00"}
FORMAT_LEFTOVERS = {"filesystem": "ext4", "label": "borgbackup", "format_erase": False, "format_confirm": ""}


@pytest.fixture
def st():
    return store.Store()


@pytest.fixture
def options(monkeypatch):
    saved = {"stored": {}, "written": [], "accept": True}

    def replace(new_options):
        saved["written"].append(new_options)
        if saved["accept"]:
            saved["stored"] = new_options
        return saved["accept"]
    monkeypatch.setattr(legacyoptions.supervisor, "stored_options", lambda: saved["stored"])
    monkeypatch.setattr(legacyoptions.supervisor, "replace_options", replace)
    return saved


def test_nothing_to_do_writes_nothing(st, options):
    options["stored"] = dict(CURRENT)
    result = legacyoptions.migrate(st)
    assert result == legacyoptions.Result() and options["written"] == []


def test_production_state_empty_clients_and_format_leftovers_are_removed(st, options):
    options["stored"] = {**CURRENT, **FORMAT_LEFTOVERS, "clients": []}
    result = legacyoptions.migrate(st)
    assert sorted(result.removed) == sorted(["clients", *FORMAT_LEFTOVERS])
    assert options["stored"] == CURRENT, "gültige Optionen bleiben vollständig"
    assert [c["name"] for c in st.clients()] == ["homeassistant"]
    assert legacyoptions.migrate(st).removed == [], "beim nächsten Start nichts mehr zu tun"


def test_mount_options_is_removed_too(st, options):
    options["stored"] = {**CURRENT, "mount_options": "noatime"}
    assert legacyoptions.migrate(st).removed == ["mount_options"]
    assert options["stored"] == CURRENT


def test_old_clients_are_imported_with_their_retention(st, options, ssh_key, other_ssh_key):
    laptop = {"name": "laptop", "public_key": ssh_key, "append_only": True, "allowed_from": "192.168.1.0/24",
              "prune": True, "keep_daily": 7, "keep_weekly": 4, "keep_monthly": 0, "keep_within": "2d",
              "check": ["sun"], "passphrase": "x"}
    nas = {"name": "nas", "public_key": other_ssh_key, "prune": False, "keep_daily": 3}
    options["stored"] = {**CURRENT, "clients": [laptop, nas]}
    result = legacyoptions.migrate(st)
    assert result.imported == ["laptop", "nas"] and result.removed == ["clients"]
    imported = st.get("laptop")
    assert imported["retention"] == "custom" and imported["keep"] == {"daily": 7, "weekly": 4}
    assert imported["keep_within"] == "2d"
    assert imported["allowed_mode"] == "range" and imported["allowed_from"] == "192.168.1.0/24"
    assert not {"append_only", "passphrase", "check", "prune"} & set(imported), "ohne Gegenstück, nicht übernommen"
    assert st.get("nas")["retention"] == "alle", "ohne prune hat die alte Version nichts gelöscht"
    assert options["stored"] == CURRENT


def test_prune_without_rules_keeps_everything():
    old = {"name": "x", "public_key": "k", "prune": True}
    assert legacyoptions.client_from_old_option(old)["retention"] == "alle"


def test_existing_clients_stay_unchanged(st, options, ssh_key):
    st.upsert({"name": "laptop-neu", "public_key": ssh_key, "retention": "lang"})
    options["stored"] = {**CURRENT, "clients": [{"name": "laptop", "public_key": ssh_key, "prune": False}]}
    result = legacyoptions.migrate(st)
    assert result.already_present == ["laptop"] and result.imported == []
    assert st.get("laptop") is None and st.get("laptop-neu")["retention"] == "lang"
    assert result.removed == ["clients"]


def test_invalid_old_client_keeps_the_option(st, options):
    broken = {"name": "alt", "public_key": "kein schlüssel", "prune": False}
    options["stored"] = {**CURRENT, **FORMAT_LEFTOVERS, "clients": [broken]}
    result = legacyoptions.migrate(st)
    assert list(result.failed) == ["alt"] and result.kept == ["clients"]
    assert options["stored"] == {**CURRENT, "clients": [broken]}, "nichts geht verloren"


def test_refused_write_is_reported(st, options):
    options["stored"] = {**CURRENT, "format_erase": False}
    options["accept"] = False
    result = legacyoptions.migrate(st)
    assert result.write_failed and result.removed == ["format_erase"]
    assert options["stored"] == {**CURRENT, "format_erase": False}


def test_has_name_or_key(st, ssh_key, other_ssh_key):
    st.upsert({"name": "laptop", "public_key": ssh_key})
    assert ssh.has_name_or_key(st, "laptop", "")
    assert ssh.has_name_or_key(st, "anders", "  " + ssh_key.replace(" ", "   ") + " ")
    assert not ssh.has_name_or_key(st, "anders", other_ssh_key)
    assert not ssh.has_name_or_key(st, "anders", "kaputt")
