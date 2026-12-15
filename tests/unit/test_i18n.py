# SPDX-License-Identifier: GPL-3.0-or-later
"""Übersetzung: Sprachwahl, Texte mit Platzhaltern, Sprachdateien und das Sammelwerkzeug."""

import importlib.util
import json
import pathlib

import pytest
from borgsrv import core, i18n, sources, store, web
from borgsrv.sources import base

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _tool():
    spec = importlib.util.spec_from_file_location("i18n_tool", ROOT / "tools" / "i18n.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def english(tmp_path, monkeypatch):
    (tmp_path / "en.json").write_text(json.dumps({
        "Client nicht gefunden.": "Client not found.",
        "Zur Bestätigung genau „{name}“ eintippen.": "Type exactly “{name}” to confirm.",
        "{n} Tag": "{n} day", "{n} Tage": "{n} days",
        "Rechner/Server (SSH)": "Computer/server (SSH)",
        "leer bleibt deutsch": "",
    }), encoding="utf-8")
    (tmp_path / "kaputt.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(i18n, "LOCALE_DIR", str(tmp_path))
    i18n.catalog.cache_clear()
    yield
    i18n.catalog.cache_clear()


def test_source_language_returns_text_unchanged():
    assert i18n.current() == "de"
    assert i18n.tr("Client nicht gefunden.") == "Client nicht gefunden."
    assert i18n.tr("{count} gelöscht", count=3) == "3 gelöscht"
    assert i18n.tr("Das Namensschema braucht genau einmal {clientname}.") == \
        "Das Namensschema braucht genau einmal {clientname}.", "ohne Werte keine Platzhalter füllen"
    assert i18n.tr_later("Text") == "Text"
    assert i18n.tr_plural("{n} Tag", "{n} Tage", 1, n=1) == "1 Tag"
    assert i18n.tr_plural("{n} Tag", "{n} Tage", 7, n=7) == "7 Tage"


def test_translation_follows_the_chosen_language(english):
    assert i18n.languages() == ["de", "en"], "nur gültige Sprachnamen"
    with i18n.use("en"):
        assert i18n.current() == "en"
        assert i18n.tr("Client nicht gefunden.") == "Client not found."
        assert i18n.tr("Zur Bestätigung genau „{name}“ eintippen.", name="sda") == "Type exactly “sda” to confirm."
        assert i18n.tr("Fehlt noch.") == "Fehlt noch.", "ohne Übersetzung bleibt der deutsche Text"
        assert i18n.tr("leer bleibt deutsch") == "leer bleibt deutsch"
        assert store.retention_text({"retention": "custom", "keep": {"daily": 1, "weekly": 0}}) == "1 day"
    assert i18n.current() == "de"
    assert i18n.catalog("fr") == {} and i18n.catalog("../x") == {}


@pytest.mark.parametrize("header, language", [
    ("en-US,en;q=0.9,de;q=0.8", "en"),
    ("fr-FR, de;q=0.5, en;q=0.7", "en"),
    ("fr, it", "de"),
    ("de-DE", "de"),
    ("en;q=0, de", "de"),
    ("en;q=1.2.3", "de"),
    ("", "de"),
    (None, "de"),
])
def test_language_from_accept_language(english, header, language):
    assert i18n.choose(header) == language


def test_language_endpoint_and_kind_texts(english):
    app = type("App", (), {"sources": sources.Sources(core.Core(store.Store()))})()
    with i18n.use("en"):
        answer = web.route(app, "GET", "/language", {})
        described = base.Source.describe(type("Ssh", (base.Source,), {"display_label": "Rechner/Server (SSH)"})(None))
    assert answer["language"] == "en" and answer["languages"] == ["de", "en"]
    assert answer["messages"]["Client nicht gefunden."] == "Client not found."
    assert "leer bleibt deutsch" not in answer["messages"]
    assert described["label"] == "Computer/server (SSH)" and described["badge"] is None


def test_missing_locale_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(i18n, "LOCALE_DIR", str(tmp_path / "fehlt"))
    assert i18n.languages() == ["de"]
    assert i18n.choose("en") == "de"


def test_tool_collects_texts_from_server_and_ui():
    tool = _tool()
    texts = tool.all_texts()
    assert "Client nicht gefunden." in texts, "Python tr()"
    assert "Rechner, Server oder NAS sichern mit borg über einen SSH-Key. Die Aufbewahrung regelt die App." in texts
    assert "{n} Tage" in texts, "tr_plural mit beiden Formen"
    assert "Kopiert" in texts, "Oberfläche tr()"
    assert any(t.startswith("Ohne Hauptschlüssel neu anfangen?\n\nDie App erzeugt") and t.endswith("eintragen:")
               for t in texts), "aneinandergehängte Zeichenketten"
    assert "Übersicht" in texts, "Text aus index.html"
    assert tool.placeholders("Port {port} {question}, {{wörtlich}}") == {"port", "question"}


def test_tool_update_and_check(tmp_path, monkeypatch):
    tool = _tool()
    monkeypatch.setattr(tool, "LOCALES", tmp_path)
    known = {"A {x}", "B"}
    (tmp_path / "en.json").write_text(json.dumps({"B": "Bee", "weg": "gone"}), encoding="utf-8")
    path = tool.update("en", known)
    assert json.loads(path.read_text(encoding="utf-8")) == {"A {x}": "", "B": "Bee"}
    path.write_text(json.dumps({"A {x}": "A {y}", "C": "c"}), encoding="utf-8")
    assert tool.problems(path, known) == ["en.json: Platzhalter passen nicht bei 'A {x}'",
                                          "en.json: unbekannter Text 'C'"]


def test_shipped_language_files_are_valid():
    tool = _tool()
    known = tool.all_texts()
    for path in sorted(tool.LOCALES.glob("*.json")):
        assert tool.problems(path, known) == []
