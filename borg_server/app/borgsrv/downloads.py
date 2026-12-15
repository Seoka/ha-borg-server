# SPDX-License-Identifier: GPL-3.0-or-later
"""Archive aus der Oberfläche herunterladen: tar.gz (direkt), zip und 7z (optional mit Passwort),
für HA-Archive auch als HA-Backup (.tar), auf Wunsch mit neuem Schlüssel, für Shelly-Archive das volle
Backup als ZIP für den Shelly, für entschlüsselt abgelegte Fritzbox-Sicherungen die Sicherungsdatei mit
neuem Kennwort. Neuer Schlüssel und neues Kennwort stehen nur im Eintrag des Downloads (``secret``).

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

from . import fritzexport, haagent, hacrypt, hatar, repo, shellybackup, store, util

FORMATS = ("tar.gz", "zip", "7z", "ha", "ha-newkey", "shelly", "fritzbox")
KEEP_SECONDS = 24 * 3600

_lock = threading.Lock()
_items = {}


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
    return {k: it.get(k) for k in ("token", "archive", "fmt", "state", "message", "filename", "size", "secret")}


def _filename(archive, fmt):
    extension = {"ha": "tar", "ha-newkey": "tar", "shelly": "zip", "fritzbox": "export"}.get(fmt, fmt)
    suffix = {"shelly": "-shelly-backup", "ha-newkey": "-neuer-schluessel", "fritzbox": "-neues-kennwort"}
    return f"{archive}{suffix.get(fmt, '')}.{extension}"


def start(archive, fmt, password, archives):
    """Download anfordern. Liefert den Eintrag (state 'bereit' sofort bei tar.gz)."""
    if fmt not in FORMATS:
        raise DownloadError("Format: tar.gz, zip, 7z, ha, ha-newkey, shelly oder fritzbox.")
    a = next((x for x in archives if x["name"] == archive), None)
    if not a or a["checkpoint"]:
        raise DownloadError("Archiv nicht gefunden.")
    if password and fmt not in ("zip", "7z"):
        raise DownloadError("Ein Passwort geht nur bei zip und 7z.")
    if fmt in ("ha", "ha-newkey"):
        info = hatar.decode_comment(a.get("comment"))
        if not haagent.is_ha_client(a.get("client")) or not info:
            raise DownloadError("Als HA-Backup lassen sich nur Archive von Home Assistant herunterladen.")
        if fmt == "ha-newkey" and hatar.stored_encrypted(info["layout"]):
            raise DownloadError("Teile dieses Backups liegen noch verschlüsselt im Archiv (beim Ankommen fehlte "
                                "der Schlüssel); mit neuem Schlüssel geht es deshalb nicht.")
        if fmt == "ha-newkey" and not hatar.key_fingerprints(info["layout"]):
            raise DownloadError("Dieses Backup kam unverschlüsselt an; einen neuen Schlüssel gibt es nur für "
                                "verschlüsselt angekommene und entschlüsselt abgelegte Backups.")
    if fmt == "fritzbox" and not str(a.get("client") or "").startswith(store.FRITZBOX_PREFIX):
        raise DownloadError("Mit neuem Kennwort lassen sich nur Sicherungen von Fritzboxen herunterladen.")
    if fmt == "shelly" and not str(a.get("client") or "").startswith(store.SHELLY_PREFIX):
        raise DownloadError("Als Shelly-Backup lassen sich nur Archive von Shellys herunterladen.")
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
    try:
        need = (a.get("size") or 0) * (1 if it["fmt"] in ("ha", "ha-newkey") else 2)
        if need and need > util.free_bytes():
            raise DownloadError(f"Zu wenig Platz auf der Platte (brauche etwa {need / 2**30:.1f} GiB).")
        if it["fmt"] in ("ha", "ha-newkey"):
            new_key = hacrypt.new_key() if it["fmt"] == "ha-newkey" else None
            haagent.rebuild_archive(a["name"], hatar.decode_comment(a.get("comment")), out, a.get("client"),
                                    new_key)
            it["secret"] = new_key
        elif it["fmt"] == "shelly":
            _extract(a["name"], tmp)
            _pack_shelly_backup(tmp, out)
        elif it["fmt"] == "fritzbox":
            _extract(a["name"], tmp)
            it["secret"] = _pack_fritzbox_export(tmp, out)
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


def _extract(archive, tmp):
    os.makedirs(tmp, exist_ok=True)
    os.chown(tmp, *repo.borg_ids())
    with repo.gate.read():
        r = subprocess.run(util.borg_ro(["extract", f"{repo.REPO}::{archive}"]), cwd=tmp,
                           capture_output=True, text=True, env=util.borg_ro_env(), timeout=48 * 3600)
    if r.returncode not in (0, 1):
        raise DownloadError(f"Entpacken: {(r.stderr or r.stdout).strip()[-300:]}")


def _pack_shelly_backup(tmp, out):
    source = os.path.join(tmp, shellybackup.BACKUP_DIR)
    if os.path.isdir(source):
        info = util.read_json(os.path.join(tmp, "backup-info.json"), {})
        shellybackup.pack_backup(source, info.get("zip_entries") or [], out)
    elif os.path.isfile(os.path.join(tmp, "backup.zip")):
        shutil.copyfile(os.path.join(tmp, "backup.zip"), out)
    else:
        raise DownloadError("Dieses Archiv enthält kein volles Backup des Shellys (nur Einstellungen).")


def _pack_fritzbox_export(tmp, out):
    names = sorted(f[:-len(fritzexport.TEMPLATE_SUFFIX)] for f in os.listdir(tmp)
                   if f.endswith(fritzexport.TEMPLATE_SUFFIX))
    if not names:
        raise DownloadError("Diese Sicherung liegt verschlüsselt im Archiv (kein Kennwort hinterlegt oder "
                            "Entschlüsseln aus); sie lässt sich so, wie sie ist, als zip oder tar.gz laden.")
    template, values = fritzexport.load_decrypted(tmp, names[0])
    password = fritzexport.new_password()
    with open(out, "wb") as f:
        f.write(fritzexport.with_new_password(template, values, password))
    return password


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
