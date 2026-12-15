# SPDX-License-Identifier: GPL-3.0-or-later
"""Plugin-Schnittstelle der Herkunftsarten: Verzeichnis, Grundgerüst und Kern."""

import threading

import pytest
from borgsrv import core, repo, sources, store, util, web
from borgsrv.sources import base


def _sources(st):
    return sources.Sources(core.Core(st))


def test_every_kind_is_unique_and_found():
    assert sources.KINDS == ("ssh", "sync", "ha", "shelly", "fritzbox"), "Reihenfolge wie in der Oberfläche"
    assert len(set(sources.KINDS)) == len(sources.KINDS)
    assert sources.source_class("fehlt") is None
    assert sources.class_for({}) is sources.DEFAULT, "alte SSH-Clients haben keine Art"
    assert sources.class_for({"kind": "shelly"}).kind == "shelly"


def test_ports_routes_and_status_keys_do_not_collide():
    plugins = _sources(store.Store())
    with_port = plugins.with_port()
    assert len({s.container_port for s in with_port}) == len(with_port)
    assert len({s.port_route for s in with_port}) == len(with_port) and all(s.port_state_key for s in with_port)
    patterns = [(r.method, r.pattern) for r in plugins.routes()]
    assert len(set(patterns)) == len(patterns)
    core_patterns = {(m, p) for m, p, _ in web.ROUTES}
    assert not core_patterns & set(patterns), "Plugins überschreiben keine Aufrufe des Kerns"
    keys = [s.status_key for s in plugins if s.status_key]
    assert sorted(keys) == ["fritzbox", "ha_backups", "shelly", "sync"]
    downloads = [fmt for cls in sources.CLASSES for fmt in cls.downloads]
    assert len(set(downloads)) == len(downloads)


def test_base_source_does_nothing_special():
    plain = base.Source(core.Core(store.Store()))
    plain.prepare()
    plain.ensure_secrets()
    plain.secrets_changed()
    plain.apply(True)
    plain.refresh()
    plain.start(threading.Event())
    plain.stop()
    plain.wake()
    plain.on_updated({}, {})
    base.Source.on_saving({}, {})
    base.Source.on_removing({})
    base.Source.check_conflicts({}, [])
    base.Source.validate_settings({}, {})
    assert base.Source.validate({"name": "x"}, None) == {"name": "x"}
    assert base.Source.builtin_clients() == [] and base.Source.reserved_names() == ()
    assert base.Source.public_fields({}) == {} and base.Source.display_title({}) is None
    assert base.Source.allows_range("10.0.0.*") is False
    assert plain.can_create() is None and plain.on_created({}) is None and plain.on_deleted({}) is None
    assert plain.setup_info({}) == {} and plain.errors() == {} and plain.view() is None
    assert plain.routes() == () and plain.describe_archive({}) == {}
    assert plain.client_status({}, {}) is False
    assert plain.created_message({"name": "x"}) == "-Client 'x' angelegt."


def test_core_finds_clients_by_kind_and_reports_wrong_kind():
    st = store.Store()
    st.upsert({"name": "handy", "kind": "sync"})
    c = core.Core(st)
    assert [x["name"] for x in c.clients("sync")] == ["handy"]
    assert c.client("handy", "shelly") is None and c.client("handy")["name"] == "handy"
    with pytest.raises(core.ApiError) as e:
        c.existing_client("fehlt")
    assert e.value.status == 404
    with pytest.raises(core.ApiError) as e:
        c.existing_client("handy", "shelly", "Nur Shellys.")
    assert e.value.status == 400 and str(e.value) == "Nur Shellys."
    assert c.client_view({"name": "x"}) == {"name": "x"}
    c.changed()
    c.clients_changed()
    entered = []
    with c.repo_turn():
        entered.append(True)
    assert entered == [True]


def test_core_work_dirs_live_on_the_disk():
    c = core.Core(store.Store())
    assert c.state_file("x.json") == f"{repo.WORK}/x.json"
    assert c.work_dir("plugin-test").startswith(repo.WORK)
    assert c.ready() == (util.is_mounted() and repo.exists())


def test_store_modify_changes_only_matching_clients():
    st = store.Store()
    st.upsert({"name": "handy", "kind": "sync"})
    assert st.modify("handy", lambda c: {**c, "title": "Neu"}, kind="shelly") is None
    assert st.modify("fehlt", lambda c: c) is None
    assert st.modify("handy", lambda c: None) is None
    assert st.modify("handy", lambda c: {**c, "title": "Neu"})["title"] == "Neu"
    assert st.get("handy")["title"] == "Neu"

    def refuse(client, others):
        raise store.ValidationError("nein")
    with pytest.raises(store.ValidationError, match="nein"):
        st.modify("handy", lambda c: {**c, "title": "Anders"}, check=refuse)
    assert st.get("handy")["title"] == "Neu"


def test_take_settings_removes_only_old_keys():
    st = store.Store()
    util.write_json(store.SETTINGS_FILE, {"alt": 1, "check": "mon"})
    assert st.take_settings(("alt", "fehlt")) == {"alt": 1}
    assert util.read_json(store.SETTINGS_FILE, {}) == {"check": "mon"}
    assert st.take_settings(("alt",)) == {}


def test_every_kind_describes_itself_for_the_ui():
    described = [s.describe() for s in _sources(store.Store())]
    assert [d["kind"] for d in described] == list(sources.KINDS)
    for d in described:
        assert d["label"] and d["option_label"] and d["add_label"] and d["add_text"], d["kind"]
        if d["port"]:
            assert d["port"]["route"] and d["port"]["state_key"] and d["port"]["example"] and d["port"]["missing"]
        assert all(x["label"] for x in d["downloads"])
    by_kind = {d["kind"]: d for d in described}
    assert by_kind["ha"]["own_retention"] and by_kind["ha"]["detects_address"]
    assert by_kind["shelly"]["shows_allowed"] is False and by_kind["shelly"]["name_prefix"] == "shelly-"
    assert by_kind["fritzbox"]["new_client"] == {"overdue_hours": 0, "retention": "alle"}
    assert [x["format"] for x in by_kind["ha"]["downloads"]] == ["ha", "ha-newkey"]
    assert by_kind["ha"]["downloads"][1]["secret_hint"]
