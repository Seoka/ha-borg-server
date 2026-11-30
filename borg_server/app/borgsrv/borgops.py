"""Status je Client (aus dem gemeinsamen Repo) und Wartung: prune je Client, dann compact und check."""

import datetime as dt
import os
import threading

from . import naming, repo, store, util

MAINT_FILE = os.path.join(util.STATE_DIR, "maintenance.json")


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
                self.items = repo.archives(force=force, template=self.store.settings()["archive_template"])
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
        for c in self.store.clients():
            name = c["name"]
            own = self.client_archives(name)
            done = [a for a in own if not a["checkpoint"]]
            last = done[-1] if done else None
            e = {
                "state": "fehler" if self.error else ("ok" if done else "leer"),
                "error": self.error,
                "archives": len(done),
                "checkpoints": len(own) - len(done),
                "last_archive": last["name"] if last else None,
                "last_backup": util.iso(util.parse_time(last["time"])) if last else None,
                "size": last.get("size") if last else None,
                "maintenance": maint.get(name),
            }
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

def prune(c, template):
    """prune für einen Client nach seinen Regeln (nur seine Archive)."""
    name = c["name"]
    res = {"name": name, "state": "ok", "message": "", "steps": [], "at": util.iso(util.now())}
    rules = store.keep_rules(c)
    within = c.get("keep_within")
    if not rules and not within:
        res["message"] = "alles behalten"
        return res
    args = ["prune", "--glob-archives", naming.glob(template, name)]
    if within:
        args.append(f"--keep-within={within}")
    args += [f"--keep-{k}={v}" for k, v in rules.items()]
    util.log.info(f"[{name}] prune {' '.join(args[3:])}")
    r = repo.write(args + [repo.REPO], timeout=6 * 3600)
    if r.returncode != 0:
        res.update(state="fehler", message=f"prune: {repo.short_error(r)}")
        util.log.warning(f"[{name}] {res['message']}")
    else:
        res["steps"].append("prune")
    return res


def compact():
    util.log.info("compact")
    with repo.gate.exclusive():
        r = repo.write(["compact", repo.REPO], timeout=12 * 3600)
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
