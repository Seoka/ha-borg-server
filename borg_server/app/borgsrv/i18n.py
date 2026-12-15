# SPDX-License-Identifier: GPL-3.0-or-later
"""Übersetzung sichtbarer Texte.

Deutsch ist die Ausgangssprache: Jeder Text steht im Code auf Deutsch und ist zugleich sein eigener
Schlüssel. Weitere Sprachen liegen als ``locales/<sprache>.json`` (deutscher Text → Übersetzung).
Fehlt eine Übersetzung, bleibt der deutsche Text. Im Code heißt die Übersetzung ``tr(text)``,
Konstanten werden mit ``tr_later(text)`` vorgemerkt und erst bei der Ausgabe mit ``tr`` übersetzt. Platzhalter heißen ``{name}`` und werden mit
benannten Werten gefüllt, in Python wie in der Oberfläche. Nur Texte mit Platzhaltern werden so
befüllt; wörtliche geschweifte Klammern stehen dort doppelt (``{{``).

Die Sprache gilt je Anfrage (``use``); ohne Anfrage, etwa für Meldungen an Home Assistant, gilt die
Ausgangssprache.
"""

import contextlib
import contextvars
import functools
import json
import os
import re

SOURCE_LANGUAGE = "de"
LOCALE_DIR = os.environ.get("LOCALE_DIR", os.path.join(os.path.dirname(__file__), "..", "locales"))
LANGUAGE_RE = re.compile(r"^[a-z]{2,3}$")

_language = contextvars.ContextVar("language", default=SOURCE_LANGUAGE)


@functools.lru_cache(maxsize=None)
def catalog(language):
    """Übersetzungen einer Sprache (leer für die Ausgangssprache oder eine unbekannte Sprache)."""
    if language == SOURCE_LANGUAGE or not LANGUAGE_RE.match(language or ""):
        return {}
    try:
        with open(os.path.join(LOCALE_DIR, f"{language}.json"), encoding="utf-8") as f:
            return {key: text for key, text in json.load(f).items() if text}
    except (OSError, ValueError):
        return {}


def languages():
    """Alle verfügbaren Sprachen, die Ausgangssprache zuerst."""
    try:
        files = sorted(os.listdir(LOCALE_DIR))
    except OSError:
        files = []
    found = [name[:-5] for name in files if name.endswith(".json") and LANGUAGE_RE.match(name[:-5])]
    return [SOURCE_LANGUAGE, *(lang for lang in found if lang != SOURCE_LANGUAGE)]


def _wishes(accept_language):
    weighted = []
    for position, part in enumerate((accept_language or "").split(",")):
        tag, _sep, params = part.strip().partition(";")
        weight = 1.0
        match = re.search(r"q=([0-9.]+)", params)
        if match:
            try:
                weight = float(match.group(1))
            except ValueError:
                weight = 0.0
        if tag and weight > 0:
            weighted.append((-weight, position, tag.split("-")[0].lower()))
    return [lang for _w, _p, lang in sorted(weighted)]


def choose(accept_language):
    """Passende Sprache zu einem ``Accept-Language``-Kopf; sonst die Ausgangssprache."""
    available = languages()
    for wish in _wishes(accept_language):
        if wish in available:
            return wish
    return SOURCE_LANGUAGE


def current():
    """Sprache der laufenden Anfrage."""
    return _language.get()


@contextlib.contextmanager
def use(language):
    """Innerhalb des Blocks Texte in ``language`` liefern."""
    token = _language.set(language)
    try:
        yield
    finally:
        _language.reset(token)


def tr(text, **params):
    """``text`` in der aktuellen Sprache, Platzhalter ``{name}`` mit ``params`` gefüllt."""
    translated = catalog(_language.get()).get(text, text)
    return translated.format(**params) if params else translated


def tr_plural(one, other, count, **params):
    """Einzahl ``one`` bei ``count == 1``, sonst Mehrzahl ``other``; beide werden wie bei ``tr`` übersetzt."""
    return tr(one if count == 1 else other, **params)


def tr_later(text):
    """Text nur zum Übersetzen vormerken (für Konstanten); übersetzt wird später mit ``tr``."""
    return text

