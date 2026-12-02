#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Versionsnummer der App und der Integration lesen und setzen.

Auf develop trägt die Version immer die Kennung „-develop“ (z. B.
0.5.8-develop): die nächste Patch-Version nach dem letzten Release. Ein
Release (release/* oder hotfix/*) setzt die echte Nummer, der automatische
Rückweg main → develop (sync-develop.yaml) setzt danach wieder die Kennung.

    tools/version.py get                 aktuelle Version (config.yaml)
    tools/version.py set 0.5.8           Version in config.yaml und manifest.json setzen
    tools/version.py develop             Version auf <nächste Patch>-develop setzen
                                         (nichts zu tun, wenn sie die Kennung schon trägt)
    tools/version.py check-release       Fehler, wenn die Version die Kennung trägt

Geändert wird nur die eine Versionszeile je Datei, sonst nichts (darauf
verlässt sich der develop-Wächter).
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "borg_server" / "config.yaml"
MANIFEST = ROOT / "custom_components" / "borg_server" / "manifest.json"
SUFFIX = "-develop"
CONFIG_RE = re.compile(r'^version: *"?([^"\s]+)"?[ \t]*$', re.M)
MANIFEST_RE = re.compile(r'^(\s*"version":\s*)"[^"]*"', re.M)


def get():
    m = CONFIG_RE.search(CONFIG.read_text())
    if not m:
        sys.exit(f"{CONFIG}: keine Zeile version: gefunden")
    return m.group(1)


def put(version):
    if not re.fullmatch(r"\d+\.\d+\.\d+(-develop)?", version):
        sys.exit(f"ungültige Version {version!r} (erwartet X.Y.Z oder X.Y.Z{SUFFIX})")
    text = CONFIG.read_text()
    new, n = CONFIG_RE.subn(f'version: "{version}"', text, count=1)
    if n != 1:
        sys.exit(f"{CONFIG}: keine Zeile version: gefunden")
    CONFIG.write_text(new)
    text = MANIFEST.read_text()
    new, n = MANIFEST_RE.subn(lambda m: f'{m.group(1)}"{version}"', text, count=1)
    if n != 1:
        sys.exit(f"{MANIFEST}: kein Feld version gefunden")
    json.loads(new)
    MANIFEST.write_text(new)


def next_develop(version):
    if version.endswith(SUFFIX):
        return version
    major, minor, patch = (int(x) for x in version.split("."))
    return f"{major}.{minor}.{patch + 1}{SUFFIX}"


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "get" and len(argv) == 2:
        print(get())
    elif cmd == "set" and len(argv) == 3:
        put(argv[2])
    elif cmd == "develop" and len(argv) == 2:
        old = get()
        new = next_develop(old)
        if new != old:
            put(new)
        print(new)
    elif cmd == "check-release" and len(argv) == 2:
        v = get()
        if v.endswith(SUFFIX):
            sys.exit(f"Version {v} trägt die develop-Kennung; vor dem Release mit "
                     f"„tools/version.py set X.Y.Z“ die echte Nummer setzen.")
        print(v)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
