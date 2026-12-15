# SPDX-License-Identifier: GPL-3.0-or-later
"""Titel und Text des GitHub-Releases aus RELEASE_NOTES.md."""

import importlib.util
from pathlib import Path

TOOL = Path(__file__).resolve().parents[2] / "tools" / "release_notes.py"
spec = importlib.util.spec_from_file_location("release_notes", TOOL)
release_notes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release_notes)

NOTES = """# Release Notes

## 0.5.13 – Fritzbox-Sicherungen

### Neu

- Briefkasten.

## 0.5.12

- Alt.
"""


def test_section_with_and_without_title():
    assert release_notes.section(NOTES, "0.5.13") == ("0.5.13 – Fritzbox-Sicherungen", "### Neu\n\n- Briefkasten.\n")
    assert release_notes.section(NOTES, "0.5.12") == ("0.5.12", "- Alt.\n")
    assert release_notes.section(NOTES, "0.5.1") == ("0.5.1", "")


def test_main_writes_title_and_text(tmp_path, monkeypatch):
    source = tmp_path / "RELEASE_NOTES.md"
    source.write_text(NOTES, encoding="utf-8")
    monkeypatch.setattr(release_notes, "NOTES", source)
    notes, title = tmp_path / "n.md", tmp_path / "t.txt"
    release_notes.main(["x", "0.5.13", str(notes), str(title)])
    assert title.read_text() == "0.5.13 – Fritzbox-Sicherungen" and "Briefkasten" in notes.read_text()
    assert release_notes.NOTES.name == "RELEASE_NOTES.md"
    release_notes.main(["x", "9.9.9", str(notes), str(title)])
    assert title.read_text() == "9.9.9" and notes.read_text() == "Version 9.9.9\n"
