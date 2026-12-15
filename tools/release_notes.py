# SPDX-License-Identifier: GPL-3.0-or-later
"""Abschnitt einer Version aus RELEASE_NOTES.md: Titel und Text für das GitHub-Release.

Aufruf: release_notes.py <version> <text-datei> <titel-datei>
"""

import re
import sys
from pathlib import Path

NOTES = Path(__file__).resolve().parent.parent / "RELEASE_NOTES.md"


def section(text, version):
    """(Titel, Text) des Abschnitts ``## <version> – …``; ohne Abschnitt Titel = Version, Text leer."""
    heading = re.compile(rf"^## {re.escape(version)}(?:[ \t]+[–-][ \t]+(.*))?[ \t]*$", re.M)
    match = heading.search(text)
    if not match:
        return version, ""
    end = re.compile(r"^## ", re.M).search(text, match.end())
    body = text[match.end():end.start() if end else len(text)].strip()
    title = f"{version} – {match.group(1)}" if match.group(1) else version
    return title, body + "\n"


def main(argv):
    """Schreibt Text und Titel der Version in die beiden Dateien."""
    version, notes_file, title_file = argv[1:4]
    title, body = section(NOTES.read_text(encoding="utf-8"), version)
    Path(notes_file).write_text(body or f"Version {version}\n", encoding="utf-8")
    Path(title_file).write_text(title, encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv)
