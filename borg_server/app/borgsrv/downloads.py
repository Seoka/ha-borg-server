"""Archive aus der Oberfläche herunterladen: tar.gz (direkt), zip und 7z (optional mit Passwort),
für HA-Archive auch als HA-Backup (.tar).

tar.gz wird beim Herunterladen erzeugt. zip, 7z und HA-Backup werden vorher auf
der Platte gebaut (7z/zip brauchen die Dateien entpackt) und 24 Stunden bzw.
bis zum Neustart zum Herunterladen bereitgehalten.
"""

import os
import secrets
import shutil
import subprocess
import threading
import time

from . import haagent, repo, util

FORMATS = ("tar.gz", "zip", "7z", "ha")
KEEP_SECONDS = 24 * 3600
SEVENZIP = next((p for p in ("/usr/bin/7zz", "/usr/bin/7z") if os.path.exists(p)), "7z")

_lock = threading.Lock()
_items = {}   # token -> dict(archive, fmt, state, path, filename, message, expires)


class DownloadError(Exception):
    pass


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
    return {k: it.get(k) for k in ("token", "archive", "fmt", "state", "message", "filename", "size")}


def _filename(archive, fmt):
    return f"{archive}.{ 'tar' if fmt == 'ha' else fmt}"


def start(archive, fmt, password, archives):
    """Download anfordern. Liefert den Eintrag (state 'bereit' sofort bei tar.gz)."""
    if fmt not in FORMATS:
        raise DownloadError("Format: tar.gz, zip, 7z oder ha.")
    a = next((x for x in archives if x["name"] == archive), None)
    if not a or a["checkpoint"]:
        raise DownloadError("Archiv nicht gefunden.")
    if password and fmt not in ("zip", "7z"):
        raise DownloadError("Ein Passwort geht nur bei zip und 7z.")
    if fmt == "ha":
        info = haagent.decode_comment(a.get("comment"))
        if a.get("client") != haagent.CLIENT or not info:
            raise DownloadError("Als HA-Backup lassen sich nur Archive von Home Assistant herunterladen.")
    tok = secrets.token_urlsafe(18)
    it = {"token": tok, "archive": archive, "fmt": fmt, "filename": _filename(archive, fmt),
          "state": "bereit" if fmt == "tar.gz" else "läuft", "message": "", "expires": time.time() + KEEP_SECONDS,
          "size": a.get("size")}
    with _lock:
        _items[tok] = it
    if fmt != "tar.gz":
        threading.Thread(target=_build, args=(it, a, password), daemon=True, name=f"download-{tok[:6]}").start()
    return view(tok)


def _free():
    st = os.statvfs(util.MOUNT_POINT)
    return st.f_bavail * st.f_frsize


def _build(it, a, password):
    tmp = os.path.join(repo.workdir("tmp"), f"dl-{it['token'][:10]}")
    out = os.path.join(_dir(), f"{it['token'][:10]}-{it['filename']}")
    try:
        need = (a.get("size") or 0) * (1 if it["fmt"] == "ha" else 2)
        if need and need > _free():
            raise DownloadError(f"Zu wenig Platz auf der Platte (brauche etwa {need / 2**30:.1f} GiB).")
        if it["fmt"] == "ha":
            bid = haagent.decode_comment(a.get("comment"))["meta"]["backup_id"]
            haagent.rebuild(bid, out)
        else:
            os.makedirs(tmp, exist_ok=True)
            os.chown(tmp, *repo.borg_ids())
            with repo.gate.read():
                r = subprocess.run(["su-exec", util.BORG_USER, "borg", "extract", "--bypass-lock",
                                    f"{repo.REPO}::{a['name']}"], cwd=tmp, capture_output=True, text=True,
                                   env={**os.environ, **util.borg_env()}, timeout=48 * 3600)
            if r.returncode not in (0, 1):
                raise DownloadError(f"Entpacken: {(r.stderr or r.stdout).strip()[-300:]}")
            cmd = [SEVENZIP, "a", "-bd", "-y", "-snl", f"-t{it['fmt']}", out, "."]
            if password:
                cmd.insert(2, f"-p{password}")
                cmd.insert(3, "-mhe=on" if it["fmt"] == "7z" else "-mem=AES256")
            r = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, timeout=48 * 3600)
            if r.returncode not in (0, 1):
                raise DownloadError(f"{it['fmt']} packen: {(r.stderr or r.stdout).strip()[-300:]}")
        it.update(state="bereit", path=out, size=os.path.getsize(out))
        util.log.info(f"Download {it['filename']} bereit ({it['size'] / 2**20:.0f} MiB).")
    except Exception as e:  # noqa: BLE001 - in der Oberfläche zeigen
        it.update(state="fehler", message=str(e))
        util.log.warning(f"Download {it['filename']}: {e}")
        if os.path.exists(out):
            os.unlink(out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def stream_targz(archive, wfile):
    """tar.gz direkt aus dem Repo streamen."""
    with repo.gate.read():
        borg = subprocess.Popen(["su-exec", util.BORG_USER, "borg", "export-tar", "--bypass-lock",
                                 f"{repo.REPO}::{archive}", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env={**os.environ, **util.borg_env()})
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
