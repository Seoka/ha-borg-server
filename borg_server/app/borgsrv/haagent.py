# SPDX-License-Identifier: GPL-3.0-or-later
"""Borg als Backup-Speicherort für Home Assistant.

Die Integration custom_components/borg_server spricht diese API an. Ablauf:

1. HA lädt ein Backup hoch -> es landet sofort als Datei in der Warteschlange
   auf der Platte (das gemeinsame Repo kann gerade von einem Client belegt sein).
2. Ein Hintergrund-Thread übernimmt es, sobald das Repo frei ist: Das äußere
   tar und alle inneren ``*.tar.gz`` werden entpackt und als ein Dateibaum per
   ``borg import-tar`` gespeichert (dedupliziert), Name nach Schema mit dem
   Client ``homeassistant``. Metadaten und Aufbau stehen im Archiv-Kommentar.
3. Zum Herunterladen/Wiederherstellen baut die App das Backup wieder
   zusammen (gleiche Dateinamen, innere Archive neu gepackt).

Verschlüsselte HA-Backups lassen sich nicht entpacken und werden unverändert
gespeichert. Erreichbar nur im internen Netz von Home Assistant und mit dem
Token, das die App per Supervisor-Erkennung übergibt.
"""

import datetime as dt
import io
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import threading
import time

from . import buffer, hatar, naming, repo, transfer, util

CLIENT = "homeassistant"
COMPRESSION = "auto,zstd,10"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CHUNK = 1024 * 1024
RETRY_SECONDS = 600

_cfg = {"template": lambda: naming.DEFAULT_TEMPLATE, "on_change": lambda: None, "clients": lambda: None}
_busy = {"importing": None}
_uploads = {}
_wake = threading.Event()
_state_lock = threading.Lock()


class AgentError(Exception):
    """Fehler mit HTTP-Status für die API."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def configure(template_fn, on_change, clients_fn):
    """Rückrufe der App: Namensschema, Änderung melden, Clientnamen."""
    _cfg["template"] = template_fn
    _cfg["on_change"] = on_change
    _cfg["clients"] = clients_fn


def _archives():
    return repo.archives(template=_template(), clients=_cfg["clients"]())


def _template():
    return _cfg["template"]()


def check_id(backup_id):
    """Backup-ID prüfen (Zeichen und Länge); liefert sie zurück."""
    if not ID_RE.match(backup_id or ""):
        raise AgentError(400, "Ungültige Backup-ID.")
    return backup_id


def _need_disk():
    if not util.is_mounted() or not repo.exists():
        raise AgentError(503, "Backup-Platte nicht eingehängt.")



def spool_dir():
    """Ordner der Warteschlange bis 0.4.x (wird weiter übernommen)."""
    return repo.workdir("ha-spool")


def _spool(backup_id, ext):
    return os.path.join(spool_dir(), f"{backup_id}.{ext}")


def _blobs():
    """Gepufferte HA-Backups im Puffer: {id: meta der Einheit} (jüngstes je ID)."""
    b = transfer.get()
    if not b.ready():
        return {}
    return {m["backup_id"]: m for m in b.units() if m.get("type") == "blob" and m.get("state") == "complete"}


def _spooled():
    """Hochgeladen, aber noch nicht im Repo: {id: meta}. Puffer und (bis 0.4.x) Ordner ha-spool."""
    out = {}
    for f in sorted(os.listdir(spool_dir())):
        if f.endswith(".json"):
            bid = f[:-5]
            if os.path.exists(_spool(bid, "tar")):
                out[bid] = util.read_json(os.path.join(spool_dir(), f), {}).get("meta", {})
    for bid, m in _blobs().items():
        out[bid] = m.get("meta", {})
    return out


class _Source:
    """Ein gepuffertes Backup: Datei im alten Ordner oder Einheit im Puffer."""

    def __init__(self, backup_id):
        self.backup_id = backup_id
        self.blob = _blobs().get(backup_id)
        self.path = None if self.blob else _spool(backup_id, "tar")
        if not self.blob and not os.path.exists(self.path):
            raise AgentError(404, "Backup nicht gefunden.")

    @property
    def size(self):
        return self.blob["size"] if self.blob else os.path.getsize(self.path)

    def open(self):
        if self.blob:
            return io.BufferedReader(buffer.BlobReader(transfer.get(), self.blob), CHUNK)
        return open(self.path, "rb")

    def drop(self):
        if self.blob:
            transfer.get().remove_unit(self.blob["uid"])
        else:
            _remove_legacy_spool_files(self.backup_id)


def open_queued(backup_id):
    """Noch nicht übernommenes Backup als (offene Datei, Größe), sonst None."""
    if backup_id not in _spooled():
        return None
    source = _Source(backup_id)
    return source.open(), source.size


def _deletions_file():
    return os.path.join(repo.workdir(), "ha-delete.json")


def _deletions():
    return util.read_json(_deletions_file(), [])


def _set_deletions(names):
    util.write_json(_deletions_file(), sorted(set(names)))


def _mark_for_deletion(archive_name):
    _set_deletions(_deletions() + [archive_name])


def _remove_legacy_spool_files(backup_id):
    removed = False
    for ext in ("tar", "json"):
        if os.path.exists(_spool(backup_id, ext)):
            os.unlink(_spool(backup_id, ext))
            removed = True
    return removed



def _archived():
    """Im Repo: {backup_id: (archivname, info)}; zum Löschen vorgemerkte fehlen."""
    if not repo.exists():
        return {}
    gone = set(_deletions())
    out = {}
    for a in _archives():
        if a.get("client") != CLIENT or a["checkpoint"] or a["name"] in gone:
            continue
        info = hatar.decode_comment(a.get("comment"))
        if info and info.get("meta", {}).get("backup_id"):
            out[info["meta"]["backup_id"]] = (a["name"], info)
    return out


def list_backups():
    _need_disk()
    items = {bid: info["meta"] for bid, (_, info) in _archived().items()}
    items.update(_spooled())
    return sorted(items.values(), key=lambda m: m.get("date") or "")


def get_backup(backup_id):
    check_id(backup_id)
    for m in list_backups():
        if m.get("backup_id") == backup_id:
            return m
    raise AgentError(404, "Backup nicht gefunden.")


def delete_backup(backup_id):
    check_id(backup_id)
    _need_disk()
    with _state_lock:
        found = _remove_legacy_spool_files(backup_id)
        blob = _blobs().get(backup_id)
        if blob:
            transfer.get().remove_unit(blob["uid"])
            found = True
        archived = _archived().get(backup_id)
        if archived:
            _mark_for_deletion(archived[0])
            found = True
    if not found:
        raise AgentError(404, "Backup nicht gefunden.")
    util.log.info(f"HA-Backup {backup_id} gelöscht (im Repo zum Löschen vorgemerkt).")
    _wake.set()


def upload(backup_id, meta, read, length):
    """Tar-Stream in die Warteschlange schreiben (die Übernahme folgt im Hintergrund)."""
    check_id(backup_id)
    _need_disk()
    buf = transfer.get()
    if not buf.ready():
        raise AgentError(503, "Puffer nicht bereit.")
    uid = f"ha-{backup_id}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
    writer = buffer.BlobWriter(buf, uid, {"backup_id": backup_id},
                               on_wait=lambda: util.log.info(f"HA-Backup {backup_id}: Puffer voll, warte auf Platz ..."))
    _uploads[backup_id] = {"since": util.iso(util.now()), "bytes": 0, "size": length or meta.get("size")}
    _cfg["on_change"]()
    received = _receive_into(writer, backup_id, read, length)
    with _state_lock:
        _replace_earlier_version(buf, backup_id, uid, writer, meta)
    buf.close()
    _uploads.pop(backup_id, None)
    util.log.info(f"HA-Backup {backup_id} angenommen ({received / 2**20:.0f} MiB, im Puffer), Übernahme ins Repo folgt.")
    _wake.set()
    return received


def _receive_into(writer, backup_id, read, length):
    received = 0
    try:
        for chunk in read():
            writer.write(chunk)
            received += len(chunk)
            _uploads[backup_id]["bytes"] = received
        if length is not None and received != length:
            raise AgentError(400, f"Unvollständig: {received} von {length} Bytes.")
    except buffer.BufferFull as e:
        _abort_upload(writer, backup_id)
        raise AgentError(507, "Puffer voll (20 GiB), das Repo war zu lange belegt.") from e
    except AgentError:
        _abort_upload(writer, backup_id)
        raise
    except (ConnectionError, OSError) as e:
        _abort_upload(writer, backup_id)
        raise AgentError(500, f"Übertragung abgebrochen: {e}") from e
    return received


def _abort_upload(writer, backup_id):
    writer.abort()
    _uploads.pop(backup_id, None)


def _replace_earlier_version(buf, backup_id, uid, writer, meta):
    earlier_blob = _blobs().get(backup_id)
    archived = _archived().get(backup_id)
    if archived:
        _mark_for_deletion(archived[0])
    writer.finish({"meta": meta, "received": util.iso(util.now())})
    if earlier_blob and earlier_blob["uid"] != uid:
        buf.remove_unit(earlier_blob["uid"])
    _remove_legacy_spool_files(backup_id)


def _wait_while_client_writes_directly():
    importing = _busy["importing"]
    while repo.direct_writer_active():
        if not importing["waiting"]:
            importing["waiting"] = True
            _cfg["on_change"]()
        time.sleep(10)
    if importing["waiting"]:
        importing.update(waiting=False, since=util.iso(util.now()))
        _cfg["on_change"]()


def _import(backup_id):
    meta = _spooled().get(backup_id) or {}
    when = util.parse_time(meta.get("date")) or util.now()
    names = [a["name"] for a in _archives()]
    template = _template()
    counter = naming.counter_for(template, CLIENT, names, _cfg["clients"]())
    name = naming.unique_name(template, CLIENT, when, set(names), counter=counter)
    src = _Source(backup_id).open()
    lay = hatar.layout(src)
    comment = hatar.encode_comment(meta, lay)
    stamp = when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + "+00:00"
    errors = {}
    rd, wr = os.pipe()

    def producer():
        try:
            with os.fdopen(wr, "wb") as w, tarfile.open(fileobj=w, mode="w|", format=tarfile.PAX_FORMAT) as out:
                hatar.flatten(src, lay, out)
        except Exception as e:
            errors["flatten"] = e

    t = threading.Thread(target=producer, daemon=True)
    t.start()
    cmd = ["su-exec", util.BORG_USER, "borg", "import-tar", "--lock-wait", repo.LOCK_WAIT,
           "--compression", COMPRESSION, "--timestamp", stamp, "--comment", comment, f"{repo.REPO}::{name}", "-"]
    with os.fdopen(rd, "rb") as r:
        proc = subprocess.run(cmd, stdin=r, capture_output=True, env={**os.environ, **util.borg_env()},
                              timeout=24 * 3600)
    t.join()
    src.close()
    if errors or proc.returncode not in (0, 1):
        repo.write(["delete", f"{repo.REPO}::{name}"], timeout=3600)
        err = errors.get("flatten") or proc.stderr.decode(errors="replace").strip()[-300:]
        raise RuntimeError(f"Übernahme fehlgeschlagen: {err}")
    return name


def rebuild(backup_id, dest):
    """Backup aus dem Repo wieder als HA-Backup-tar nach ``dest`` schreiben."""
    archived = _archived().get(backup_id)
    if not archived:
        raise AgentError(404, "Backup nicht gefunden.")
    name, info = archived
    tmpdir = repo.workdir("tmp", f"rebuild-{backup_id}-{secrets.token_hex(4)}")
    try:
        with repo.gate.read():
            proc = subprocess.Popen(util.borg_ro(["export-tar", f"{repo.REPO}::{name}", "-"]),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=util.borg_ro_env())
            exported = tarfile.open(fileobj=proc.stdout, mode="r|")
            with tarfile.open(dest, mode="w", format=tarfile.PAX_FORMAT) as out:
                try:
                    hatar.rebuild_into(info["layout"], exported, out, os.path.join(tmpdir, "inner"))
                except hatar.LayoutMismatch as e:
                    raise AgentError(500, str(e)) from e
            exported.close()
            proc.stdout.close()
            proc.wait()
            if proc.returncode not in (0, 1):
                raise AgentError(500, f"export-tar: {proc.stderr.read().decode(errors='replace')[-300:]}")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return dest


def _process_queue(retry_after):
    deleted = _delete_marked_archives()
    imported = False
    for backup_id in list(_spooled()):
        if retry_after.get(backup_id, 0) > time.time():
            continue
        try:
            _import_queued(backup_id)
            imported = True
            retry_after.pop(backup_id, None)
        except Exception as e:
            retry_after[backup_id] = time.time() + RETRY_SECONDS
            util.log.warning(f"HA-Backup {backup_id}: {e}")
    return deleted or imported


def _delete_marked_archives():
    deleted = False
    for name in _deletions():
        with repo.write_lock:
            r = repo.write(["delete", f"{repo.REPO}::{name}"], timeout=6 * 3600)
        if r.returncode == 0 or "does not exist" in (r.stdout + r.stderr):
            with _state_lock:
                _set_deletions([n for n in _deletions() if n != name])
            util.log.info(f"HA-Archiv {name} gelöscht.")
            deleted = True
        else:
            util.log.warning(f"HA-Archiv {name} löschen: {repo.short_error(r)}")
    return deleted


def _import_queued(backup_id):
    _busy["importing"] = {"backup_id": backup_id, "since": util.iso(util.now()), "waiting": False}
    _cfg["on_change"]()
    try:
        _wait_while_client_writes_directly()
        with repo.write_lock:
            source = _Source(backup_id)
            name = _import(backup_id)
    finally:
        _busy["importing"] = None
    repo.invalidate()
    with _state_lock:
        _settle_after_import(backup_id, source, name)
    util.log.info(f"HA-Backup {backup_id} entpackt im Repo gesichert: {name}")


def _settle_after_import(backup_id, source, name):
    queued_now = _Source(backup_id) if backup_id in _spooled() else None
    if queued_now is None:
        _mark_for_deletion(name)
        _wake.set()
    elif (queued_now.blob or {}).get("uid") == (source.blob or {}).get("uid"):
        queued_now.drop()
    else:
        _mark_for_deletion(name)


def start_worker():
    """Übernahme-Thread starten."""
    threading.Thread(target=worker, daemon=True, name="ha-worker").start()


def worker():
    """Hintergrund-Thread: vorgemerkte Archive löschen, Hochgeladenes übernehmen; Fehlschläge nach 10 min erneut."""
    failed = {}
    while True:
        if util.is_mounted() and repo.exists():
            try:
                if _process_queue(failed):
                    repo.invalidate()
                    _cfg["on_change"]()
            except Exception as e:
                util.log.warning(f"HA-Warteschlange: {e}")
        _wake.wait(RETRY_SECONDS)
        _wake.clear()


def receiving():
    """Laufende Uploads von Home Assistant (Menge, Gesamtgröße, seit wann)."""
    return [dict(v, backup_id=k) for k, v in list(_uploads.items())]


def status():
    """Kurzübersicht für Oberfläche und MQTT."""
    if not util.is_mounted() or not repo.exists():
        return {"enabled": True, "backups": 0, "pending": 0, "last_backup": None, "size": 0}
    try:
        arch = _archived()
        pending = _spooled()
    except (repo.RepoError, OSError) as e:
        return {"enabled": True, "error": str(e)}
    metas = [info["meta"] for _, info in arch.values()] + list(pending.values())
    last = max((m.get("date") for m in metas if m.get("date")), default=None)
    return {"enabled": True, "backups": len(metas), "pending": len(pending), "last_backup": last,
            "size": sum(m.get("size") or 0 for m in metas), "importing": _busy["importing"],
            "receiving": receiving()}


def wake():
    """Warteschlange bald abarbeiten."""
    _wake.set()
