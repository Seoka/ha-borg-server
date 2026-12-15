# SPDX-License-Identifier: GPL-3.0-or-later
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
import pwd
import shutil
import threading
from contextlib import contextmanager

from . import naming, util
from .i18n import tr

REPO = os.path.join(util.MOUNT_POINT, "borg")
WORK = os.path.join(util.MOUNT_POINT, ".borgsrv")
SERVE_CONFIG = os.environ.get("BORGSRV_SERVE_CONFIG", "/etc/borgsrv/serve.json")
SESSIONS = os.environ.get("BORGSRV_SESSIONS", "/run/borgsrv/sessions")
LOCK_WAIT = "43200"
DELETE_BATCH = 50
DIRECT_WRITING_STATES = ("verbunden", "sichert")

write_lock = threading.Lock()


class _ReadGate:
    """Viele Leser oder ein compact."""

    def __init__(self):
        self.cond = threading.Condition()
        self.readers = 0
        self.compacting = False

    @contextmanager
    def read(self):
        """Als Leser eintreten; wartet, solange compact läuft."""
        with self.cond:
            while self.compacting:
                self.cond.wait()
            self.readers += 1
        try:
            yield
        finally:
            with self.cond:
                self.readers -= 1
                self.cond.notify_all()

    @contextmanager
    def exclusive(self):
        """Für compact eintreten; wartet, bis kein Leser mehr liest."""
        with self.cond:
            while self.compacting or self.readers:
                self.cond.wait()
            self.compacting = True
        try:
            yield
        finally:
            with self.cond:
                self.compacting = False
                self.cond.notify_all()


gate = _ReadGate()


class RepoError(RuntimeError):
    pass


def exists():
    """Gibt es das gemeinsame Repo?"""
    return os.path.isfile(os.path.join(REPO, "config"))


def available():
    """Platte eingehängt und Repo vorhanden?"""
    return util.is_mounted() and exists()


def borg_ids():
    """UID und GID des Benutzers borg."""
    p = pwd.getpwnam(util.BORG_USER)
    return p.pw_uid, p.pw_gid


def workdir(*parts):
    """Arbeitsordner der App auf der Platte (wird angelegt)."""
    path = os.path.join(WORK, *parts)
    os.makedirs(path, exist_ok=True)
    return path


_FOOTER = ("Platform:", "Linux:", "Borg:", "PID:", "sys.argv:", "SSH_ORIGINAL_COMMAND:")


def short_error(r):
    """Letzte aussagekräftige Zeile (ohne borgs Fußzeilen nach einem Traceback)."""
    lines = [x for x in (r.stdout + r.stderr).strip().splitlines()
             if x.strip() and not x.strip().startswith(_FOOTER)]
    return (lines[-1] if lines else tr("unbekannter Fehler"))[:300]


def write(args, timeout=None):
    """Schreibender borg-Aufruf auf das Repo (Aufrufer hält write_lock)."""
    return util.borg([args[0], "--lock-wait", LOCK_WAIT, *args[1:]], timeout=timeout)


def delete_archives(names):
    """Archive in Paketen löschen (Aufrufer hält write_lock); liefert das erste fehlgeschlagene Ergebnis oder None."""
    for i in range(0, len(names), DELETE_BATCH):
        r = write(["delete", REPO, *names[i:i + DELETE_BATCH]], timeout=6 * 3600)
        if r.returncode != 0:
            return r
    return None



def write_serve_config(template, clients, buffer_cfg=None):
    """Konfiguration für den Wächter (Repo, Schema, Clients, Puffer, Zeitzone) schreiben."""
    os.makedirs(os.path.dirname(SERVE_CONFIG), exist_ok=True)
    os.makedirs(SESSIONS, exist_ok=True)
    os.chown(SESSIONS, *borg_ids())
    os.chmod(SESSIONS, 0o755)
    data = {"repo": REPO, "template": template, "clients": list(clients), "sessions": SESSIONS,
            "tz": os.environ.get("TZ") or _tz_name()}
    if buffer_cfg:
        data["buffer"] = buffer_cfg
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



def ensure(template, clients):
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
        rename_all(template, clients=clients, owner_of=lambda name: client)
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
        raise RepoError(tr("Repo anlegen fehlgeschlagen: {error}", error=short_error(r)))
    util.log.info(f"Gemeinsames Repo angelegt: {REPO}")


def clear_stale_locks():
    """Sperren eines abgebrochenen Laufs aufheben. Nur aufrufen, solange kein sshd und kein borg läuft.

    Nach einem harten Stopp (Neustart des Supervisors, Absturz) bleibt die Sperre der
    letzten Sitzung im Repo liegen. Der neue Container hat eine andere Host-ID, also
    hält borg sie nicht für verwaist, und jeder Client würde bis zur Wartezeit (12 h)
    hängen. Dasselbe gilt für die Sperre im Cache von borg, die ein beim Stoppen
    abgebrochenes ``borg create`` der App liegen lassen kann. Gibt die Inhaber der
    aufgehobenen Sperren zurück, sonst None.
    """
    lock_dirs = [REPO, *glob.glob(os.path.join(util.borg_env()["BORG_CACHE_DIR"], "*"))]
    found = [d for d in lock_dirs if os.path.exists(os.path.join(d, "lock.exclusive"))
             or os.path.exists(os.path.join(d, "lock.roster"))]
    if not found:
        return None
    holders = sorted({h for d in found if os.path.isdir(os.path.join(d, "lock.exclusive"))
                      for h in os.listdir(os.path.join(d, "lock.exclusive"))})
    r = util.borg(["break-lock", REPO], timeout=120)
    if r.returncode != 0:
        raise RepoError(tr("Verwaiste Sperre ließ sich nicht aufheben: {error}", error=short_error(r)))
    return holders or ["unbekannt"]


def _count(path):
    r = util.run(util.borg_ro(["list", "--short", path]), env=util.borg_ro_env(), timeout=600)
    return len(r.stdout.split()) if r.returncode == 0 else 0


def rename_all(template, old_template=None, clients=None, owner_of=None):
    """Alle Archive nach Schema benennen (nach Übernahme oder geändertem Schema).

    Client je Archiv: owner_of(name), sonst aus dem Namen nach old_template. Laufende
    Nummern ({counter}) werden je Client in zeitlicher Reihenfolge neu vergeben.
    """
    items = archives(force=True, path=REPO, template=old_template, clients=clients)
    names = {a["name"] for a in items}
    counters = {}
    done = 0
    for a in sorted(items, key=lambda x: x["time"]):
        old = a["name"]
        client = owner_of(old) if owner_of else a.get("client")
        if not client:
            util.log.warning(f"Archiv {old}: Client unbekannt, Name bleibt.")
            continue
        n = counters.get(client, 0) + (0 if a["checkpoint"] else 1)
        counters[client] = n
        suffix = ".checkpoint" if a["checkpoint"] else ""
        new = naming.unique_name(template, client, util.parse_time(a["time"]), names - {old},
                                 end=util.parse_time(a.get("time_end") or a["time"]), counter=max(n, 1), suffix=suffix)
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
    invalidate()
    return done



_STATE_PRIORITY = {"sichert": 3, "wartet": 2, "verbunden": 1}


def sessions():
    """Laufende Client-Verbindungen (vom Serve-Wächter gemeldet): {client: zustand}."""
    out = {}
    for f in glob.glob(os.path.join(SESSIONS, "*.json")):
        d = util.read_json(f, None)
        if not d:
            continue
        try:
            os.kill(int(d["pid"]), 0)
        except (ProcessLookupError, ValueError, KeyError):
            try:
                os.unlink(f)
            except OSError:
                pass
            continue
        except PermissionError:
            pass
        cur = out.get(d["client"])
        if not cur or _STATE_PRIORITY.get(d.get("state"), 0) > _STATE_PRIORITY.get(cur.get("state"), 0):
            out[d["client"]] = {k: d.get(k) for k in ("state", "reason", "mode", "bytes", "since", "updated")}
    return out


def direct_writer_active():
    """Schreibt gerade ein Client direkt ins Repo (Puffer voll oder kein Puffer) und hält es damit?"""
    return any(v.get("mode") == "direkt" and v.get("state") in DIRECT_WRITING_STATES for v in sessions().values())



_cache = {}
_cache_lock = threading.Lock()


def stamp(path=REPO):
    """Kennzeichen des letzten Commits (jüngste Indexdatei) oder None."""
    idx = glob.glob(os.path.join(path, "index.*"))
    return max((os.path.getmtime(p), p) for p in idx) if idx else None


def new_archive_name(template, client_name, clients, now):
    """Freier Name nach dem Schema der App für ein neues Archiv dieses Clients."""
    names = [a["name"] for a in archives(template=template, clients=clients)]
    counter = naming.counter_for(template, client_name, names, clients)
    return naming.unique_name(template, client_name, now, set(names), counter=counter)


def archives(force=False, path=REPO, template=None, clients=None):
    """Alle Archive (ältestes zuerst) mit Client, Zeit, Größe; zwischengespeichert bis zum nächsten Commit."""
    if not os.path.isfile(os.path.join(path, "config")):
        return []
    current = stamp(path)
    with _cache_lock:
        c = _cache.get(path)
        if not force and c and c["stamp"] == current and c["template"] == template and c["clients"] == clients:
            return c["items"]
    with gate.read():
        r = util.run(["su-exec", util.BORG_USER, "python3", "-m", "borgsrv.repoinfo", path],
                     env={**util.borg_env(), "PYTHONPATH": util.APP_DIR}, timeout=1800)
    if r.returncode != 0:
        raise RepoError(f"Archivliste: {short_error(r)}")
    items = json.loads(r.stdout)["archives"]
    for a in items:
        a["client"] = naming.owner(template, a["name"], clients) if template else None
        a["checkpoint"] = naming.is_checkpoint(a["name"])
    with _cache_lock:
        _cache[path] = {"stamp": current, "template": template, "clients": clients, "items": items}
    return items


def invalidate():
    """Zwischengespeicherte Archivliste verwerfen."""
    with _cache_lock:
        _cache.clear()


def total_size():
    """Größe des Repo-Ordners in Bytes oder None."""
    r = util.run(["du", "-sb", REPO], timeout=900)
    try:
        return int(r.stdout.split()[0])
    except (IndexError, ValueError):
        return None
