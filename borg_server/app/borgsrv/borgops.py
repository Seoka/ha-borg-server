"""Repo-Status (letztes Backup, Archive, Größe) und lokale Wartung je Client."""

import datetime as dt
import glob
import json
import os
import threading

from . import store, util

STATUS_FILE = os.path.join(util.STATE_DIR, "repos.json")
MAINT_FILE = os.path.join(util.STATE_DIR, "maintenance.json")
_lock = threading.Lock()


def repo_path(name):
    return os.path.join(util.REPO_ROOT, name)


def is_repo(name):
    return os.path.isfile(os.path.join(repo_path(name), "config"))


def last_commit(name):
    """Zeitpunkt des letzten Commits: index.* wird bei jedem Commit neu geschrieben."""
    times = [os.path.getmtime(p) for p in glob.glob(os.path.join(repo_path(name), "index.*"))]
    return max(times) if times else None


def _dir_size(path):
    r = util.run(["du", "-sb", path], timeout=600)
    try:
        return int(r.stdout.split()[0])
    except (IndexError, ValueError):
        return None


def _parse_time(s):
    if not s:
        return None
    t = dt.datetime.fromisoformat(s)
    if t.tzinfo is None:
        t = t.astimezone()  # borg liefert lokale Zeit ohne Zone
    return t


def _short_error(out):
    lines = [x for x in out.strip().splitlines() if x.strip()]
    text = lines[-1] if lines else "unbekannter Fehler"
    if "passphrase" in out.lower():
        return "verschlüsselt: Passphrase fehlt oder ist falsch"
    if "lock" in out.lower() and "timeout" in out.lower():
        return "gesperrt (Backup läuft gerade)"
    return text[:200]


class Repos:
    """Hält den Status je Repo; borg wird nur gefragt, wenn sich das Repo geändert hat."""

    def __init__(self, st: store.Store):
        self.store = st
        self.cache = util.read_json(STATUS_FILE, {})

    def _save(self):
        util.write_json(STATUS_FILE, self.cache)

    def refresh(self, force=False):
        with _lock:
            names = []
            for c in self.store.clients():
                names.append(c["name"])
                self._refresh_one(c, force)
            for n in list(self.cache):
                if n not in names:
                    del self.cache[n]
            self._save()
            return self.status()

    def _refresh_one(self, c, force):
        name = c["name"]
        e = self.cache.setdefault(name, {})
        if not util.is_mounted():
            e["state"] = "platte_fehlt"
            return
        if not is_repo(name):
            e.update({"state": "leer", "archives": 0, "last_backup": None, "last_archive": None,
                      "size": 0, "error": None, "commit": None})
            return
        commit = last_commit(name)
        if not force and e.get("commit") == commit and e.get("state") == "ok":
            return
        r = util.borg(["list", "--json", "--lock-wait", "5", repo_path(name)],
                      passphrase=c.get("passphrase"), timeout=300)
        if r.returncode == 0:
            archives = json.loads(r.stdout).get("archives", [])
            last = max(archives, key=lambda a: a.get("start") or a.get("time") or "", default=None)
            e.update({
                "state": "ok",
                "error": None,
                "archives": len(archives),
                "last_archive": last.get("name") if last else None,
                "last_backup": util.iso(_parse_time(last.get("start") or last.get("time"))) if last else None,
            })
        else:
            # Ohne Zugriff aufs Archiv-Verzeichnis: letzten Commit als Näherung
            e.update({"state": "fehler", "error": _short_error(r.stdout + r.stderr),
                      "last_backup": e.get("last_backup") or util.iso(commit)})
        e["commit"] = commit
        e["last_commit"] = util.iso(commit)
        e["size"] = _dir_size(repo_path(name))
        e["checked_at"] = util.iso(util.now())

    def status(self):
        out = {}
        maint = util.read_json(MAINT_FILE, {}).get("repos", {})
        for c in self.store.clients():
            name = c["name"]
            e = dict(self.cache.get(name, {}))
            e["maintenance"] = maint.get(name)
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
    return util.now() - _parse_time(ref) > dt.timedelta(hours=hours)


# Wartung -------------------------------------------------------------------

def maintain(c, force_check=False, only_check=False):
    """prune/compact/check für einen Client nach seinen Einstellungen."""
    name = c["name"]
    repo = repo_path(name)
    res = {"name": name, "state": "ok", "message": "", "steps": [], "at": util.iso(util.now())}
    if not is_repo(name):
        res.update(state="leer", message="Noch kein Borg-Repo (borg init vom Client fehlt).")
        return res
    pp = c.get("passphrase")

    def step(label, args, timeout=None):
        util.log.info(f"[{name}] {label}")
        r = util.borg(args, passphrase=pp, timeout=timeout)
        if r.returncode != 0:
            res.update(state="fehler", message=f"{label.split()[0]}: {_short_error(r.stdout + r.stderr)}")
            util.log.warning(f"[{name}] {res['message']}")
            return False
        res["steps"].append(label.split()[0])
        return True

    if not only_check:
        rules = store.keep_rules(c)
        within = c.get("keep_within")
        if rules or within:
            args = ["prune", "--lock-wait", "1800"]
            if within:
                args.append(f"--keep-within={within}")
            args += [f"--keep-{k}={v}" for k, v in rules.items()]
            if c.get("prune_glob"):
                args += ["--glob-archives", c["prune_glob"]]
            if not step("prune " + " ".join(args[3:]), args + [repo], timeout=6 * 3600):
                return res
        if c.get("compact", True) and not step("compact", ["compact", "--lock-wait", "1800", repo], timeout=6 * 3600):
            return res

    check = c.get("check", "never")
    today = util.now().strftime("%a").lower()[:3]
    run_check = only_check or force_check or check == "daily" or check == today
    if run_check:
        mode = "--verify-data" if c.get("check_data") else "--repository-only"
        step(f"check {mode}", ["check", "--lock-wait", "1800", mode, repo], timeout=24 * 3600)
    return res


def save_maintenance(results):
    data = util.read_json(MAINT_FILE, {"repos": {}})
    data.setdefault("repos", {})
    for r in results:
        data["repos"][r["name"]] = r
    data["last_run"] = util.iso(util.now())
    data["state"] = "fehler" if any(r["state"] == "fehler" for r in data["repos"].values()) else "ok"
    util.write_json(MAINT_FILE, data)
    return data
