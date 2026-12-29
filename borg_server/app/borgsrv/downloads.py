# SPDX-License-Identifier: GPL-3.0-or-later
"""Archive aus der Oberfläche herunterladen: tar.gz (direkt), zip und 7z (optional mit Passwort) und die
eigenen Formate der Herkunftsarten (``Source.downloads``, z. B. HA-Backup, Shelly-ZIP, Fritzbox-Sicherung mit
neuem Kennwort). Ein neuer Schlüssel oder ein neues Kennwort steht nur im Eintrag des Downloads (``secret``).

tar.gz wird beim Herunterladen erzeugt. Alle anderen Formate werden vorher auf
der Platte gebaut und 24 Stunden bzw. bis zum Neustart zum Herunterladen bereitgehalten.
"""

import os
import secrets
import shutil
import subprocess
import threading
import time

from . import repo, sources, store, util
from .i18n import tr

BASIC_FORMATS = ("tar.gz", "zip", "7z")
KEEP_SECONDS = 24 * 3600

_lock = threading.Lock()
_items = {}
_special = {fmt: d for cls in sources.CLASSES for fmt, d in cls.downloads.items()}


class DownloadError(Exception):
    pass


def formats():
    """Alle Formate, die sich anfordern lassen."""
    return BASIC_FORMATS + tuple(_special)


def _dir():
    return repo.workdir("downloads")


def cleanup():
    """Abgelaufene Dateien löschen (beim Start alle)."""
    now = time.time()
    with _lock:
        for tok, it in list(_items.items()):
            if it["expires"] < now and it["state"] != "läuft":
                if it.get("path") and os.path.exists(it["path"]):
                    os.unlink(it["path"])
                _items.pop(tok)
        keep = {it.get("path") for it in _items.values()}
    if util.is_mounted() and os.path.isdir(repo.WORK):
        for f in os.listdir(_dir()):
            p = os.path.join(_dir(), f)
            if p in keep:
                continue
            if os.path.isfile(p):
                os.unlink(p)
            else:
                shutil.rmtree(p, ignore_errors=True)
        shutil.rmtree(os.path.join(repo.WORK, "tmp"), ignore_errors=True)


def view(tok):
    it = _items.get(tok)
    if not it:
        return None
    return {k: it.get(k) for k in ("token", "archive", "fmt", "state", "message", "filename", "size", "secret")}


def _filename(archive, fmt):
    special = _special.get(fmt)
    if special:
        return f"{archive}{special.suffix}.{special.extension}"
    return f"{archive}.{fmt}"


def start(archive, fmt, password, archives):
    """Download anfordern. Liefert den Eintrag (state 'bereit' sofort bei tar.gz)."""
    if fmt not in formats():
        raise DownloadError(tr("Format: {formats} oder {last}.", formats=", ".join(formats()[:-1]), last=formats()[-1]))
    a = next((x for x in archives if x["name"] == archive), None)
    if not a or a["checkpoint"]:
        raise DownloadError(tr("Archiv nicht gefunden."))
    takes_key = fmt in _special and _special[fmt].key_hint
    if password and fmt not in ("zip", "7z") and not takes_key:
        raise DownloadError(tr("Ein Passwort geht nur bei zip und 7z."))
    if fmt in _special:
        try:
            _special[fmt].check(a)
        except store.ValidationError as e:
            raise DownloadError(str(e)) from e
    tok = secrets.token_urlsafe(18)
    it = {"token": tok, "archive": archive, "fmt": fmt, "filename": _filename(archive, fmt),
          "state": "bereit" if fmt == "tar.gz" else "läuft", "message": "", "expires": time.time() + KEEP_SECONDS,
          "size": a.get("size")}
    with _lock:
        _items[tok] = it
    if fmt != "tar.gz":
        threading.Thread(target=_build, args=(it, a, password), daemon=True, name=f"download-{tok[:6]}").start()
    return view(tok)


def _build(it, a, password):
    tmp = os.path.join(repo.workdir("tmp"), f"dl-{it['token'][:10]}")
    out = os.path.join(_dir(), f"{it['token'][:10]}-{it['filename']}")
    special = _special.get(it["fmt"])
    try:
        need = (a.get("size") or 0) * (special.needs_space if special else 2)
        if need and need > util.free_bytes():
            raise DownloadError(tr("Zu wenig Platz auf der Platte (brauche etwa {gib} GiB).", gib=f"{need / 2**30:.1f}"))
        if special:
            entered = (password,) if special.key_hint else ()
            it["secret"] = special.build(a, tmp, out, lambda *patterns: _extract(a["name"], tmp, patterns), *entered)
        else:
            _extract(a["name"], tmp)
            cmd = [util.SEVENZIP, "a", "-bd", "-y", "-snl", f"-t{it['fmt']}", out, "."]
            if password:
                cmd.insert(2, f"-p{password}")
                cmd.insert(3, "-mhe=on" if it["fmt"] == "7z" else "-mem=AES256")
            r = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, timeout=48 * 3600)
            if r.returncode not in (0, 1):
                raise DownloadError(f"{it['fmt']} packen: {(r.stderr or r.stdout).strip()[-300:]}")
        it.update(state="bereit", path=out, size=os.path.getsize(out))
        util.log.info(f"Download {it['filename']} bereit ({it['size'] / 2**20:.0f} MiB).")
    except Exception as e:
        it.update(state="fehler", message=str(e))
        util.log.warning(f"Download {it['filename']}: {e}")
        if os.path.exists(out):
            os.unlink(out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _extract(archive, tmp, patterns=()):
    os.makedirs(tmp, exist_ok=True)
    os.chown(tmp, *repo.borg_ids())
    with repo.gate.read():
        r = subprocess.run(util.borg_ro(["extract", f"{repo.REPO}::{archive}", *patterns]), cwd=tmp,
                           capture_output=True, text=True, env=util.borg_ro_env(), timeout=48 * 3600)
    if r.returncode not in (0, 1):
        raise DownloadError(f"Entpacken: {(r.stderr or r.stdout).strip()[-300:]}")


def stream_targz(archive, wfile):
    """tar.gz direkt aus dem Repo streamen."""
    with repo.gate.read():
        borg = subprocess.Popen(util.borg_ro(["export-tar", f"{repo.REPO}::{archive}", "-"]),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=util.borg_ro_env())
        gz = subprocess.Popen(["gzip", "-c", "-6"], stdin=borg.stdout, stdout=subprocess.PIPE)
        borg.stdout.close()
        try:
            shutil.copyfileobj(gz.stdout, wfile, 1024 * 1024)
        finally:
            gz.stdout.close()
            gz.wait()
            borg.wait()
    if borg.returncode not in (0, 1):
        raise DownloadError(borg.stderr.read().decode(errors="replace")[-300:])


def get(tok):
    return _items.get(tok)
