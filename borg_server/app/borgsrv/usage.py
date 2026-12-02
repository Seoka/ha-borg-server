# SPDX-License-Identifier: GPL-3.0-or-later
"""Belegung: wie viel Platz ein Archiv, ein Client oder eine Auswahl exklusiv belegt.

Jeder Chunk im Repo gehört zu genau einer Gruppe: der Menge der Archive, die ihn
nutzen. Exklusiv für eine Auswahl ist alles in Gruppen, die ganz in der Auswahl
liegen (das gäbe Löschen plus compact frei), gemeinsam der Rest der Gruppen, die
die Auswahl berühren. Gruppen gibt es wenige (aufeinanderfolgende Stände teilen
sich die meisten Chunks), darum rechnet die Oberfläche Auswahlen selbst aus.

Ein Archiv wird einmal gelesen (alle Chunk-Listen, nur Metadaten) und dann in
einer SQLite-Datenbank auf der Platte fortgeschrieben. Schlüssel ist der Inhalt
(Liste der Metadaten-Chunks), nicht die Archiv-ID: beim Umbenennen ändert sich
nur die ID, der Inhalt nicht. Gelöschte Archive werden ohne Lesen ausgetragen.

Das Lesen läuft als borg ohne Sperre (wie die Archivliste) und gibt je Chunk
die ersten 8 Bytes der ID und die gespeicherte (komprimierte) Größe aus:
``python3 -m borgsrv.usage REPO ARCHIV-ID-HEX``.
"""

import hashlib
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading

from . import repo, util

REC = struct.Struct("<8sI")
DB_NAME = "usage.sqlite"


# Lesen (als borg) ---------------------------------------------------------------

def scan(path, archive_hex, out):
    from borg.helpers import msgpack
    from borg.helpers.manifest import Manifest
    from borg.item import ArchiveItem

    from .serve import ReadView

    # Nie borgs eigenes Öffnen ohne Sperre: das würde bei einem laufenden Commit eines anderen
    # „reparieren“ (Index schreiben, unfertige Segmente löschen). ReadView liest nur.
    with ReadView(path, create=False, lock=False) as r:
        r.load()
        _, key = Manifest.load(r, (Manifest.Operation.READ,))
        aid = bytes.fromhex(archive_hex)
        meta, _, _ = key.unpack_and_verify_archive(key.decrypt(aid, r.get(aid)))
        ids = list(ArchiveItem(internal_dict=meta).get("items", []))
        out.write(hashlib.sha256(b"".join(ids)).hexdigest().encode() + b"\n")
        unpacker = msgpack.Unpacker(use_list=False)
        for cid in ids:
            cdata = r.get(cid)
            out.write(REC.pack(cid[:8], len(cdata)))
            unpacker.feed(key.decrypt(cid, cdata))
            for d in unpacker:
                for e in d.get(b"chunks") or d.get("chunks") or ():
                    out.write(REC.pack(e[0][:8], e[2]))


def main():
    from borg.logger import setup_logging

    setup_logging(level="warning")
    out = sys.stdout.buffer
    scan(sys.argv[1], sys.argv[2], out)
    out.flush()
    return 0


# Datenbank und Auswertung (in der App) ------------------------------------------------

def _int(b8):
    return int.from_bytes(b8, "little", signed=True)


class Usage:
    def __init__(self):
        self.lock = threading.Lock()        # Daten im Speicher
        self.dblock = threading.Lock()      # Datenbank (ein Schreiber)
        self.db = None
        self.db_path = None
        self.groups = {}    # gid -> (frozenset(aids), csize, nchunks)
        self.keys = {}      # Inhalt -> aid
        self.state = {"scanning": None, "pending": 0, "error": None}
        self.failed = {}    # Inhalt -> Archiv-ID, deren Lesen fehlschlug (erst nach Änderung neu versuchen)
        self.wake_event = threading.Event()
        self.paused = False
        self.proc = None

    def close(self, pause=False):
        """Datenbank schließen (vor dem Aushängen der Platte); pause: bis resume() nicht neu öffnen."""
        self.paused = self.paused or pause
        p = self.proc
        if p is not None and p.poll() is None:
            p.kill()        # laufendes Lesen abbrechen (hält sonst die Platte und die Datenbank)
        with self.dblock:
            if self.db is not None:
                self.db.close()
                self.db = self.db_path = None

    def resume(self):
        self.paused = False
        self.wake()

    def wake(self):
        self.wake_event.set()

    # Datenbank
    def _open(self):
        path = os.path.join(repo.workdir("usage"), DB_NAME)
        if self.db is not None and self.db_path == path and os.path.exists(path):
            return
        if self.db is not None:
            self.db.close()
        db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("PRAGMA temp_store=FILE")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS archives(aid INTEGER PRIMARY KEY, content TEXT UNIQUE NOT NULL);
            CREATE TABLE IF NOT EXISTS groups(gid INTEGER PRIMARY KEY, members TEXT UNIQUE NOT NULL,
                                              csize INTEGER NOT NULL, n INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS chunks(cid INTEGER PRIMARY KEY, gid INTEGER NOT NULL, csize INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS chunks_gid ON chunks(gid);
        """)
        self.db, self.db_path = db, path
        self._load()

    def _load(self):
        groups = {gid: (frozenset(int(x) for x in m.split(",")), cs, n)
                  for gid, m, cs, n in self.db.execute("SELECT gid, members, csize, n FROM groups")}
        keys = dict(self.db.execute("SELECT content, aid FROM archives"))
        with self.lock:
            self.groups, self.keys = groups, keys

    def _group(self, g, by, members):
        gid = by.get(members)
        if gid is None:
            cur = self.db.execute("INSERT INTO groups(members, csize, n) VALUES(?, 0, 0)",
                                  (",".join(str(x) for x in sorted(members)),))
            gid = cur.lastrowid
            g[gid] = [members, 0, 0]
            by[members] = gid
        return gid

    def _save(self, g, changed):
        for gid in changed:
            if gid not in g:
                continue
            _, cs, n = g[gid]
            if n <= 0:
                self.db.execute("DELETE FROM groups WHERE gid=?", (gid,))
                del g[gid]
            else:
                self.db.execute("UPDATE groups SET csize=?, n=? WHERE gid=?", (cs, n, gid))

    def _work(self):
        with self.lock:
            g = {k: list(v) for k, v in self.groups.items()}
        return g, {v[0]: k for k, v in g.items()}

    def _publish(self, g):
        with self.lock:
            self.groups = {k: (v[0], v[1], v[2]) for k, v in g.items() if v[2] > 0}
            self.keys = dict(self.db.execute("SELECT content, aid FROM archives"))

    def add(self, content, records):
        """Ein Archiv eintragen. records: (8-Byte-ID, csize) je Chunk-Verweis."""
        with self.dblock:
            if self.db is None:
                raise RuntimeError("Datenbank geschlossen")
            g, by = self._work()
            changed = set()
            db = self.db
            db.execute("BEGIN IMMEDIATE")
            try:
                aid = db.execute("INSERT INTO archives(content) VALUES(?)", (content,)).lastrowid
                db.execute("CREATE TEMP TABLE IF NOT EXISTS t(cid INTEGER PRIMARY KEY, csize INTEGER)")
                db.execute("DELETE FROM t")
                db.executemany("INSERT OR IGNORE INTO t VALUES(?, ?)", ((_int(i), cs) for i, cs in records))
                rows = db.execute("SELECT c.gid, count(*), sum(c.csize) FROM t JOIN chunks c USING(cid) "
                                  "GROUP BY c.gid").fetchall()
                for gid, n, cs in rows:
                    new = self._group(g, by, g[gid][0] | {aid})
                    db.execute("UPDATE chunks SET gid=? WHERE gid=? AND cid IN (SELECT cid FROM t)", (new, gid))
                    g[gid][1] -= cs
                    g[gid][2] -= n
                    g[new][1] += cs
                    g[new][2] += n
                    changed.update((gid, new))
                n, cs = db.execute("SELECT count(*), coalesce(sum(t.csize), 0) FROM t LEFT JOIN chunks c "
                                   "USING(cid) WHERE c.cid IS NULL").fetchone()
                if n:
                    own = self._group(g, by, frozenset({aid}))
                    db.execute("INSERT INTO chunks(cid, gid, csize) SELECT t.cid, ?, t.csize FROM t "
                               "LEFT JOIN chunks c USING(cid) WHERE c.cid IS NULL", (own,))
                    g[own][1] += cs
                    g[own][2] += n
                    changed.add(own)
                self._save(g, changed)
                db.execute("DELETE FROM t")
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            self._publish(g)
            return aid

    def remove(self, aid):
        """Ein gelöschtes Archiv austragen: seine Chunks wandern in die Gruppe ohne es (oder sind frei)."""
        with self.dblock:
            if self.db is None:
                raise RuntimeError("Datenbank geschlossen")
            g, by = self._work()
            changed = set()
            db = self.db
            db.execute("BEGIN IMMEDIATE")
            try:
                for gid in [k for k, v in g.items() if aid in v[0]]:
                    m, cs, n = g[gid]
                    rest = m - {aid}
                    if rest:
                        new = self._group(g, by, rest)
                        db.execute("UPDATE chunks SET gid=? WHERE gid=?", (new, gid))
                        g[new][1] += cs
                        g[new][2] += n
                        changed.add(new)
                    else:
                        db.execute("DELETE FROM chunks WHERE gid=?", (gid,))
                    g[gid][1] = g[gid][2] = 0
                    by.pop(m, None)
                    changed.add(gid)
                self._save(g, changed)
                db.execute("DELETE FROM archives WHERE aid=?", (aid,))
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            self._publish(g)

    # Lesen der Archive
    def _read(self, a):
        env = {**os.environ, **util.borg_env(), "PYTHONPATH": util.APP_DIR}
        with tempfile.TemporaryFile() as err:
            p = subprocess.Popen(["ionice", "-c3", "nice", "-n", "19", "su-exec", util.BORG_USER,
                                  "python3", "-m", "borgsrv.usage", repo.REPO, a["id"]],
                                 stdout=subprocess.PIPE, stderr=err, env=env)
            self.proc = p
            try:
                first = p.stdout.readline().strip().decode()
                if first and first != a["content"]:
                    raise RuntimeError("Archiv hat sich beim Lesen geändert")

                def records():
                    if not first:
                        return
                    while True:
                        b = p.stdout.read(REC.size * 4096)
                        if not b:
                            break
                        if len(b) % REC.size:
                            b += p.stdout.read(REC.size - len(b) % REC.size)
                        yield from REC.iter_unpack(b)
                    if p.wait() != 0:
                        raise RuntimeError("Lesen abgebrochen")

                if first:
                    self.add(first, records())
                if p.wait() != 0 or not first:
                    err.seek(0)
                    lines = [x for x in err.read().decode(errors="replace").splitlines() if x.strip()]
                    raise RuntimeError(lines[-1][:300] if lines else "Lesen fehlgeschlagen")
            finally:
                self.proc = None
                if p.poll() is None:
                    p.kill()
                    p.wait()

    def sync(self, items, on_change=None, stop=None):
        """Mit der Archivliste abgleichen: Gelöschtes austragen, Neues lesen (ältestes zuerst)."""
        if self.paused or not util.is_mounted() or not repo.exists() or items is None:
            return
        with self.dblock:
            self._open()
        want = {}
        for a in items:
            if a.get("content") and a.get("id"):
                want.setdefault(a["content"], a)
        with self.lock:
            known = dict(self.keys)
        for content, aid in known.items():
            if content not in want:
                self.remove(aid)
        todo = sorted((a for c, a in want.items() if c not in known and self.failed.get(c) != a["id"]),
                      key=lambda x: x["time"])
        self.state["pending"] = len(todo)
        if known.keys() - want.keys() and on_change:
            on_change()
        for a in todo:
            if (stop is not None and stop.is_set()) or self.paused:
                break
            self.state["scanning"] = a["name"]
            if on_change:
                on_change()
            try:
                with repo.gate.read():
                    self._read(a)
                self.state["error"] = None
            except Exception as e:  # noqa: BLE001 - beim nächsten geänderten Stand erneut
                if self.paused:
                    break
                self.failed[a["content"]] = a["id"]
                self.state["error"] = f"{a['name']}: {e}"
                util.log.warning(f"Belegung {a['name']}: {e}")
            self.state["pending"] -= 1
        self.state["scanning"] = None
        self.state["pending"] = 0
        if todo and on_change:
            on_change()

    def worker(self, items_fn, on_change, stop):
        while not stop.is_set():
            self.wake_event.wait(60)
            self.wake_event.clear()
            try:
                self.sync(items_fn(), on_change, stop)
            except Exception as e:  # noqa: BLE001 - Anzeige, nächste Runde neu
                self.state["error"] = str(e)
                util.log.warning(f"Belegung: {e}")

    # Auswertung
    def snapshot(self, items):
        """Archive (Name -> aid) und Gruppen für die Oberfläche, dazu Werte je Archiv und Client."""
        with self.lock:
            groups = list(self.groups.values())
            keys = dict(self.keys)
        names = {}
        for a in items:
            aid = keys.get(a.get("content"))
            if aid is not None:
                names[a["name"]] = aid
        by_aid = {}
        for n, aid in names.items():
            by_aid.setdefault(aid, []).append(n)
        owner = {a["name"]: a.get("client") for a in items}
        # Je Archiv einmal über alle Gruppen statt je Archiv über alle Gruppen (viele Archive, viele Gruppen)
        total_of, solo_of = {}, {}
        for m, cs, _ in groups:
            for aid in m:
                total_of[aid] = total_of.get(aid, 0) + cs
            if len(m) == 1:
                (only,) = m
                solo_of[only] = solo_of.get(only, 0) + cs
        per_archive = {}
        for n, aid in names.items():
            excl = solo_of.get(aid, 0) if len(by_aid[aid]) == 1 else 0
            per_archive[n] = {"exclusive": excl, "shared": total_of.get(aid, 0) - excl}
        per_client = {}
        for c in sorted({v for v in owner.values() if v}):
            mine = {aid for n, aid in names.items() if owner.get(n) == c}
            full = {aid for aid in mine if all(owner.get(n) == c for n in by_aid[aid])}
            touched = sum(cs for m, cs, _ in groups if m & mine)
            excl = sum(cs for m, cs, _ in groups if m <= full)
            per_client[c] = {"exclusive": excl, "shared": touched - excl,
                             "missing": sum(1 for a in items if a.get("client") == c and a["name"] not in names)}
        return {
            "archives": names,
            "groups": [[sorted(m), cs] for m, cs, _ in groups],
            "per_archive": per_archive,
            "per_client": per_client,
            "total": sum(cs for _, cs, _ in groups),
            "missing": [a["name"] for a in items if a["name"] not in names],
            "scanning": self.state["scanning"],
            "pending": self.state["pending"],
            "error": self.state["error"],
        }

    def freed(self, items, selected):
        """Was das Löschen der gewählten Archive (plus compact) freigäbe; None, wenn nicht alle ausgewertet."""
        snap = self.snapshot(items)
        names = snap["archives"]
        if any(n not in names for n in selected):
            return None
        sel = set(selected)
        by_aid = {}
        for n, aid in names.items():
            by_aid.setdefault(aid, []).append(n)
        full = {aid for aid, ns in by_aid.items() if all(n in sel for n in ns)}
        return sum(cs for m, cs in snap["groups"] if set(m) <= full)


usage = Usage()


if __name__ == "__main__":
    sys.exit(main())
