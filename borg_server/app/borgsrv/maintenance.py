# SPDX-License-Identifier: GPL-3.0-or-later
"""Wartung des Repos: prune je Client nach seinen Regeln, compact und check."""

import datetime as dt
import fcntl
import os
from collections import namedtuple

from . import buffer, naming, repo, store, transfer, util
from .i18n import tr

MAINT_FILE = os.path.join(util.STATE_DIR, "maintenance.json")
DEFERRED = "verschoben"


def prune_selection(archives, rules, within):
    """Wie borg prune, aber auf eine vorgegebene Archivliste (nur die eines Clients).

    archives: Einträge aus repo.archives(); liefert die Namen der zu löschenden Archive.
    """
    from borg.helpers.misc import PRUNING_PATTERNS, prune_split, prune_within
    from borg.helpers.parseformat import interval

    Info = namedtuple("Info", "name id ts")
    items = sorted((Info(a["name"], a["id"], util.parse_time(a["time"]).astimezone(dt.timezone.utc))
                    for a in archives), key=lambda x: x.ts, reverse=True)
    checkpoints = [a for a in items if naming.is_checkpoint(a.name)]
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
    failed = repo.delete_archives(gone)
    if failed:
        res.update(state="fehler", message=f"prune: {repo.short_error(failed)}")
        util.log.warning(f"[{name}] {res['message']}")
        return res
    res["steps"].append("prune")
    res["message"] = tr("{count} gelöscht", count=len(gone))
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
    """borg check (nur Repo oder mit allen Daten); liefert eine Fehlermeldung oder None."""
    mode = "--verify-data" if verify_data else "--repository-only"
    util.log.info(f"check {mode}")
    r = repo.write(["check", mode, repo.REPO], timeout=48 * 3600)
    return None if r.returncode == 0 else f"check: {repo.short_error(r)}"


def save_maintenance(results, repo_result):
    """Ergebnis der Wartung je Client und fürs Repo speichern; liefert den gespeicherten Stand."""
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
