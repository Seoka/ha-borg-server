# SPDX-License-Identifier: GPL-3.0-or-later
"""Archivliste mit Größen, ohne Sperre und ohne Cache (als Benutzer borg aufrufen).

Liest nur Manifest und Archiv-Metadaten der zuletzt committeten Fassung, darum
auch dann möglich, wenn gerade ein Client schreibt.
Aufruf: python3 -m borgsrv.repoinfo REPO  ->  JSON auf stdout
"""

import hashlib
import json
import sys

from borg.helpers.manifest import Manifest
from borg.item import ArchiveItem
from borg.logger import setup_logging

from .serve import ReadView


def _s(v):
    return v.decode() if isinstance(v, bytes) else v


def archives(path):
    # ReadView statt Repository(lock=False): borg würde sonst bei einem gerade laufenden Commit
    # eines anderen den Index neu schreiben und dessen unfertige Segmente löschen.
    with ReadView(path, create=False, lock=False) as repo:
        repo.load()
        manifest, key = Manifest.load(repo, (Manifest.Operation.READ,))
        out = []
        for info in manifest.archives.list(sort_by=("ts",)):
            e = {"name": info.name, "id": info.id.hex(), "time": info.ts.isoformat()}
            try:
                meta, _, _ = key.unpack_and_verify_archive(key.decrypt(info.id, repo.get(info.id)))
                a = ArchiveItem(internal_dict=meta)
                e.update({
                    "time_end": _s(a.get("time_end")),
                    "size": a.get("size"),
                    "csize": a.get("csize"),
                    "nfiles": a.get("nfiles"),
                    "comment": _s(a.get("comment", "")),
                    "hostname": _s(a.get("hostname", "")),
                    # Inhalt (Liste der Metadaten-Chunks): bleibt beim Umbenennen gleich, die Archiv-ID nicht
                    "content": hashlib.sha256(b"".join(a.get("items", []))).hexdigest(),
                })
            except Exception as ex:  # noqa: BLE001 - ein kaputtes Archiv nicht die Liste verderben lassen
                e["error"] = str(ex)
            out.append(e)
        return {"archives": out, "manifest_timestamp": manifest.timestamp}


def main():
    setup_logging(level="warning")
    json.dump(archives(sys.argv[1]), sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
