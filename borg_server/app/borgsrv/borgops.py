# SPDX-License-Identifier: GPL-3.0-or-later
"""Status je Client (aus dem gemeinsamen Repo) und Wartung: prune je Client, dann compact und check."""

import datetime as dt
import fcntl
import os
import threading
from collections import namedtuple

from . import buffer, repo, store, transfer, util
from .usage import usage

MAINT_FILE = os.path.join(util.STATE_DIR, "maintenance.json")
DEFERRED = "verschoben"


class Repos:
    """Status je Client; liest die Archivliste nur nach einem neuen Commit neu."""

    def __init__(self, st: store.Store):
        self.store = st
        self.error = None
        self.size = None
        self.items = []
        self._size_stamp = None
        self._lock = threading.Lock()

    def refresh(self, force=False):
        """Archivliste neu lesen, wenn sich das Repo geändert hat (oder force)."""
        with self._lock:
            if not util.is_mounted():
                self.error = "Platte nicht eingehängt."
                self.items = []
                return self.status()
            try:
                self.items = repo.archives(force=force, template=self.store.settings()["archive_template"],
                                           clients=self.store.client_names())
                self.error = None
            except repo.RepoError as e:
                self.error = str(e)
            stamp = repo.stamp()
            if force or stamp != self._size_stamp:
                self.size = repo.total_size()
                self._size_stamp = stamp
            return self.status()

    def client_archives(self, name):
        return [a for a in self.items if a.get("client") == name]

    def status(self):
        out = {}
        maint = util.read_json(MAINT_FILE, {}).get("repos", {})
        try:
            space = usage.snapshot(self.items)["per_client"]
        except Exception:  # noqa: BLE001 - Anzeige ohne Belegung
            space = {}
        active = repo.sessions()
        try:
            buffered = transfer.status()
        except Exception:  # noqa: BLE001 - Anzeige ohne Puffer
            buffered = {"clients": {}, "transferring": None}
        for c in self.store.clients():
            name = c["name"]
            own = self.client_archives(name)
            done = [a for a in own if not a["checkpoint"]]
            last = done[-1] if done else None
            pend = buffered["clients"].get(name) or {}
            pend_names = pend.get("archives") or {}
            pend_done = sorted(((t or "", n) for n, t in pend_names.items() if not repo.CHECKPOINT.search(n)))
            e = {
                "state": "fehler" if self.error else ("ok" if done else "leer"),
                "error": self.error,
                "archives": len(done),
                "checkpoints": len(own) - len(done),
                "last_archive": last["name"] if last else None,
                "last_backup": util.iso(util.parse_time(last["time"])) if last else None,
                "size": last.get("size") if last else None,
                "maintenance": maint.get(name),
                "active": active.get(name),
                "buffered": {"archives": len(pend_done), "checkpoints": len(pend_names) - len(pend_done),
                             "bytes": pend.get("bytes", 0), "names": sorted(pend_names)} if pend else None,
                "transferring": buffered.get("transferring") == name,
                "space": space.get(name),
            }
            if pend_done:
                t, n = pend_done[-1]
                bt = util.parse_time(t + "+00:00") if t else None
                if bt and (not last or bt > util.parse_time(last["time"])):
                    e.update(last_backup=util.iso(bt), last_archive=n, last_buffered=True,
                             state="ok" if not self.error else e["state"])
            e["overdue"] = overdue(c, e)
            out[name] = e
        return out


def overdue(c, e):
    hours = c.get("overdue_hours") or 0
    if not hours:
        return False
    ref = e.get("last_backup") or c.get("created_at")
    if not ref:
        return False
    return util.now() - util.parse_time(ref) > dt.timedelta(hours=hours)


# Wartung -------------------------------------------------------------------

def prune_selection(archives, rules, within):
    """Wie borg prune, aber auf eine vorgegebene Archivliste (nur die eines Clients).

    archives: Einträge aus repo.archives(); liefert die Namen der zu löschenden Archive.
    """
    from borg.helpers.misc import PRUNING_PATTERNS, prune_split, prune_within
    from borg.helpers.parseformat import interval

    Info = namedtuple("Info", "name id ts")
    items = sorted((Info(a["name"], a["id"], util.parse_time(a["time"]).astimezone(dt.timezone.utc))
                    for a in archives), key=lambda x: x.ts, reverse=True)
    checkpoints = [a for a in items if repo.CHECKPOINT.search(a.name)]
    keep_cp = checkpoints[:1] if items and checkpoints and items[0] is checkpoints[0] else []
    done = [a for a in items if a not in checkpoints]
    keep, because = [], {}
    if within:
        keep += prune_within(done, interval(within), because)
    for rule in PRUNING_PATTERNS:
        n = rules.get(rule)
        if n:
            keep += prune_split(done, rule, n, because)
    return [a.name for a in items if a not in keep and a not in keep_cp]


def prune(c, archives):
    """Archive eines Clients nach seinen Regeln löschen."""
    name = c["name"]
    res = {"name": name, "state": "ok", "message": "", "steps": [], "at": util.iso(util.now())}
    rules = store.keep_rules(c)
    within = c.get("keep_within")
    if not rules and not within:
        res["message"] = "alles behalten"
        return res
    gone = prune_selection([a for a in archives if a.get("client") == name], rules, within)
    util.log.info(f"[{name}] prune: {len(gone)} Archiv(e) löschen")
    for i in range(0, len(gone), 50):
        r = repo.write(["delete", repo.REPO, *gone[i:i + 50]], timeout=6 * 3600)
        if r.returncode != 0:
            res.update(state="fehler", message=f"prune: {repo.short_error(r)}")
            util.log.warning(f"[{name}] {res['message']}")
            return res
    res["steps"].append("prune")
    res["message"] = f"{len(gone)} gelöscht"
    return res


def compact():
    """compact löscht Segmente: nur, wenn kein Client ohne Sperre liest (Puffermodus) und kein Download läuft.

    Laufen gerade Sicherungen, wird compact auf die nächste Wartung verschoben (kein Fehler), damit die
    Wartung das Repo nicht stundenlang für die Übertragung aus dem Puffer blockiert.
    """
    gate = transfer.get().gate_path
    try:
        with buffer.flocked(gate, fcntl.LOCK_EX, timeout=60, poll=5), repo.gate.exclusive():
            util.log.info("compact")
            r = repo.write(["compact", repo.REPO], timeout=12 * 3600)
    except TimeoutError:
        util.log.info("compact verschoben: gerade laufen Sicherungen (nächste Wartung).")
        return DEFERRED
    return None if r.returncode == 0 else f"compact: {repo.short_error(r)}"


def check(verify_data):
    mode = "--verify-data" if verify_data else "--repository-only"
    util.log.info(f"check {mode}")
    r = repo.write(["check", mode, repo.REPO], timeout=48 * 3600)
    return None if r.returncode == 0 else f"check: {repo.short_error(r)}"


def save_maintenance(results, repo_result):
    data = util.read_json(MAINT_FILE, {"repos": {}})
    data.setdefault("repos", {})
    for r in results:
        data["repos"][r["name"]] = r
    data["repo"] = repo_result
    data["last_run"] = util.iso(util.now())
    bad = any(r["state"] == "fehler" for r in data["repos"].values()) or repo_result.get("state") == "fehler"
    data["state"] = "fehler" if bad else "ok"
    util.write_json(MAINT_FILE, data)
    return data
