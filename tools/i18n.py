#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Übersetzbare Texte sammeln und Sprachdateien pflegen.

Deutsch ist die Ausgangssprache: Jeder sichtbare Text steht im Code auf Deutsch in ``tr(...)``
(Python und Oberfläche), ``tr_later(...)``/``tr_plural(...)`` (Python), ``trPlural(...)``
(Oberfläche) oder als Text in ``www/index.html``. Eine Sprachdatei
``borg_server/app/locales/<sprache>.json`` ordnet jedem deutschen Text die Übersetzung zu.

    tools/i18n.py list               alle übersetzbaren Texte ausgeben
    tools/i18n.py update en          locales/en.json anlegen bzw. angleichen (neue Texte leer, alte weg)
    tools/i18n.py check              Sprachdateien prüfen (unbekannte Texte, Platzhalter); Fehler → Exit 1
"""
import ast
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "borg_server" / "app"
LOCALES = APP / "locales"
PY_FUNCTIONS = {"tr": 1, "tr_later": 1, "tr_plural": 2}
JS_CALL_RE = re.compile(r"\b(tr|trPlural)\(\s*")
JS_STRING_RE = re.compile(r'"((?:[^"\\]|\\.)*)"\s*(\+\s*)?')
PLACEHOLDER_RE = re.compile(r"(?<!\{)\{(\w+)\}(?!\})")
HTML_ATTRIBUTES = ("placeholder", "title", "aria-label")


def python_texts(path):
    """Texte aus ``tr``-Aufrufen einer Python-Datei."""
    texts = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in PY_FUNCTIONS:
            for arg in node.args[:PY_FUNCTIONS[node.func.id]]:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    texts.add(arg.value)
    return texts


def _js_strings(source, start, count):
    texts, pos = [], start
    for _ in range(count):
        parts = []
        while True:
            match = JS_STRING_RE.match(source, pos)
            if not match:
                break
            parts.append(json.loads(f'"{match.group(1)}"'))
            pos = match.end()
            while source[pos:pos + 1].isspace():
                pos += 1
            if not match.group(2):
                break
        if not parts:
            break
        texts.append("".join(parts))
        if source[pos:pos + 1] != ",":
            break
        pos += 1
        while source[pos:pos + 1].isspace():
            pos += 1
    return texts


def javascript_texts(path):
    """Texte aus ``tr``/``trPlural``-Aufrufen einer JavaScript-Datei (nur feste Zeichenketten)."""
    source = path.read_text(encoding="utf-8")
    texts = set()
    for match in JS_CALL_RE.finditer(source):
        texts.update(_js_strings(source, match.end(), 2 if match.group(1) == "trPlural" else 1))
    return texts


class _PageTexts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.texts = set()
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        for name, value in attrs:
            if name in HTML_ATTRIBUTES and value and re.search(r"[A-Za-zÄÖÜäöüß]{2}", value):
                self.texts.add(value)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip -= 1

    def handle_data(self, data):
        text = data.strip()
        if not self._skip and re.search(r"[A-Za-zÄÖÜäöüß]{2}", text):
            self.texts.add(text)


def html_texts(path):
    """Texte und Attribute (Platzhalter, Titel) einer HTML-Seite."""
    parser = _PageTexts()
    parser.feed(path.read_text(encoding="utf-8"))
    return parser.texts


def all_texts():
    """Alle übersetzbaren Texte der App."""
    texts = set()
    for path in sorted((APP / "borgsrv").rglob("*.py")):
        texts |= python_texts(path)
    for path in sorted((APP / "www").glob("*.js")):
        texts |= javascript_texts(path)
    for path in sorted((APP / "www").glob("*.html")):
        texts |= html_texts(path)
    return texts


def placeholders(text):
    """Namen der Platzhalter ``{name}`` in einem Text."""
    return set(PLACEHOLDER_RE.findall(text))


def problems(language_file, known):
    """Fehler einer Sprachdatei: unbekannte Texte und Übersetzungen mit anderen Platzhaltern."""
    found = []
    for text, translated in json.loads(language_file.read_text(encoding="utf-8")).items():
        if text not in known:
            found.append(f"{language_file.name}: unbekannter Text {text!r}")
        elif translated and placeholders(translated) != placeholders(text):
            found.append(f"{language_file.name}: Platzhalter passen nicht bei {text!r}")
    return found


def update(language, known):
    """Sprachdatei angleichen: neue Texte leer hinzufügen, nicht mehr vorhandene entfernen."""
    path = LOCALES / f"{language}.json"
    current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    merged = {text: current.get(text, "") for text in sorted(known)}
    LOCALES.mkdir(exist_ok=True)
    path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv):
    known = all_texts()
    if argv[:1] == ["list"]:
        print("\n".join(sorted(known)))
        return 0
    if len(argv) == 2 and argv[0] == "update" and re.match(r"^[a-z]{2,3}$", argv[1]) and argv[1] != "de":
        print(update(argv[1], known))
        return 0
    if argv[:1] == ["check"]:
        found = [p for path in sorted(LOCALES.glob("*.json")) for p in problems(path, known)]
        print("\n".join(found) or f"ok ({len(known)} Texte)")
        return 1 if found else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
