"""Das gemeinsame Repo aller Clients: anlegen, Übernahme alter Repos, Archivliste, Sperren.

Schreibende Aufrufe der App (HA-Import, Löschen, Umbenennen, Wartung) laufen
nacheinander unter ``write_lock`` und warten lange auf die Borg-Sperre, weil
ein Client sie während seines Backups hält. Lesende Aufrufe (Liste, Download)
umgehen die Borg-Sperre und lesen den zuletzt committeten Stand; nur
``borg compact`` (löscht Segmente) wartet, bis keiner mehr liest.
"""

import glob
import json
import os
import re
import shutil
import threading

from . import naming, util

REPO = os.path.join(util.MOUNT_POINT, "borg")
WORK = os.path.join(util.MOUNT_POINT, ".borgsrv")
SERVE_CONFIG = os.environ.get("BORGSRV_SERVE_CONFIG", "/etc/borgsrv/serve.json")
LOCK_WAIT = "43200"
CHECKPOINT = re.compile(naming.CHECKPOINT_RE + r"\Z")

write_lock = threading.Lock()


class _ReadGate:
    """Viele Leser oder ein compact."""

    def __init__(self):
        self.cond = threading.Condition()
        self.readers = 0
        self.compacting = False

    def read(self):
        gate = self

        class _Ctx:
            def __enter__(self):
                with gate.cond:
                    while gate.compacting:
                        gate.cond.wait()
                    gate.readers += 1

            def __exit__(self, *a):
                with gate.cond:
                    gate.readers -= 1
                    gate.cond.notify_all()
        return _Ctx()

    def exclusive(self):
        gate = self

        class _Ctx:
            def __enter__(self):
                with gate.cond:
                    while gate.compacting or gate.readers:
                        gate.cond.wait()
                    gate.compacting = True

            def __exit__(self, *a):
                with gate.cond:
                    gate.compacting = False
                    gate.cond.notify_all()
        return _Ctx()


gate = _ReadGate()


class RepoError(RuntimeError):
    pass


def exists():
    return os.path.isfile(os.path.join(REPO, "config"))


def borg_ids():
    import pwd

    p = pwd.getpwnam(util.BORG_USER)
    return p.pw_uid, p.pw_gid


def workdir(*parts):
    path = os.path.join(WORK, *parts)
    os.makedirs(path, exist_ok=True)
    return path


def short_error(r):
    lines = [x for x in (r.stdout + r.stderr).strip().splitlines() if x.strip()]
    return (lines[-1] if lines else "unbekannter Fehler")[:300]


def write(args, timeout=None):
    """Schreibender borg-Aufruf auf das Repo (Aufrufer hält write_lock)."""
    return util.borg([args[0], "--lock-wait", LOCK_WAIT, *args[1:]], timeout=timeout)


# Serve-Konfiguration -----------------------------------------------------------

def write_serve_config(template):
    os.makedirs(os.path.dirname(SERVE_CONFIG), exist_ok=True)
    data = {"repo": REPO, "template": template, "tz": os.environ.get("TZ") or _tz_name()}
    tmp = SERVE_CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.chmod(tmp, 0o644)
    os.replace(tmp, SERVE_CONFIG)


def _tz_name():
    try:
        return os.path.relpath(os.path.realpath("/etc/localtime"), "/usr/share/zoneinfo")
    except OSError:
        return "UTC"


# Anlegen und Übernahme -------------------------------------------------------

def ensure(template):
    """Gemeinsames Repo bereitstellen; alte Einzel-Repos (bis 0.4.6) übernehmen."""
    workdir()
    if exists():
        return
    old_root = os.path.join(util.MOUNT_POINT, "repos")
    old = sorted(d for d in glob.glob(os.path.join(old_root, "*")) if os.path.isfile(os.path.join(d, "config")))
    if old:
        counts = {d: _count(d) for d in old}
        base = max(old, key=lambda d: (counts[d], d))
        client = os.path.basename(base)
        util.log.info(f"Übernehme das Repo von „{client}“ ({counts[base]} Archive) als gemeinsames Repo.")
        os.rename(base, REPO)
        rename_all(template, owner_of=lambda name: client)
        for d in old:
            if d != base:
                util.log.warning(f"Altes Repo {d} ({counts[d]} Archive) wurde nicht übernommen und bleibt unverändert liegen.")
        return
    os.makedirs(REPO, exist_ok=True)
    os.chown(REPO, *borg_ids())
    os.chmod(REPO, 0o700)
    r = util.borg(["init", "--encryption=none", "--make-parent-dirs", REPO], timeout=300)
    if r.returncode != 0:
        shutil.rmtree(REPO, ignore_errors=True)
        raise RepoError(f"Repo anlegen fehlgeschlagen: {short_error(r)}")
    util.log.info(f"Gemeinsames Repo angelegt: {REPO}")


def _count(path):
    r = util.borg(["list", "--short", "--bypass-lock", path], timeout=600)
    return len(r.stdout.split()) if r.returncode == 0 else 0


def rename_all(template, old_template=None, owner_of=None):
    """Alle Archive nach Schema benennen (nach Übernahme oder geändertem Schema).

    Client je Archiv: owner_of(name), sonst aus dem Namen nach old_template.
    """
    items = archives(force=True, path=REPO, template=old_template)
    names = {a["name"] for a in items}
    done = 0
    for a in items:
        old = a["name"]
        client = owner_of(old) if owner_of else a.get("client")
        if not client:
            util.log.warning(f"Archiv {old}: Client unbekannt, Name bleibt.")
            continue
        suffix = ".checkpoint" if a.get("checkpoint") else ""
        new = naming.unique_name(template, client, util.parse_time(a["time"]), names - {old}, suffix=suffix)
        if new == old:
            continue
        r = write(["rename", f"{REPO}::{old}", new], timeout=3600)
        if r.returncode != 0:
            raise RepoError(f"Umbenennen {old}: {short_error(r)}")
        names.discard(old)
        names.add(new)
        done += 1
    if done:
        util.log.info(f"{done} Archiv(e) nach Schema umbenannt.")
    _cache.clear()
    return done


# Archivliste -------------------------------------------------------------------

_cache = {}
_cache_lock = threading.Lock()


def stamp(path=REPO):
    return _stamp(path)


def _stamp(path):
    idx = glob.glob(os.path.join(path, "index.*"))
    return max((os.path.getmtime(p), p) for p in idx) if idx else None


def archives(force=False, path=REPO, template=None):
    """Alle Archive (ältestes zuerst) mit Client, Zeit, Größe; zwischengespeichert bis zum nächsten Commit."""
    if not os.path.isfile(os.path.join(path, "config")):
        return []
    stamp = _stamp(path)
    with _cache_lock:
        c = _cache.get(path)
        if not force and c and c["stamp"] == stamp and c["template"] == template:
            return c["items"]
    with gate.read():
        r = util.run(["su-exec", util.BORG_USER, "python3", "-m", "borgsrv.repoinfo", path],
                     env={**util.borg_env(), "PYTHONPATH": util.APP_DIR}, timeout=1800)
    if r.returncode != 0:
        raise RepoError(f"Archivliste: {short_error(r)}")
    items = json.loads(r.stdout)["archives"]
    for a in items:
        p = naming.parse(template, a["name"]) if template else None
        a["client"] = p[0] if p else None
        a["checkpoint"] = bool(p[2]) if p else bool(CHECKPOINT.search(a["name"]))
    with _cache_lock:
        _cache[path] = {"stamp": stamp, "template": template, "items": items}
    return items


def invalidate():
    with _cache_lock:
        _cache.clear()


def total_size():
    r = util.run(["du", "-sb", REPO], timeout=900)
    try:
        return int(r.stdout.split()[0])
    except (IndexError, ValueError):
        return None
