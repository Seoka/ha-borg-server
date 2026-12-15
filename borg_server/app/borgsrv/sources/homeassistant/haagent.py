# SPDX-License-Identifier: GPL-3.0-or-later
"""Borg als Backup-Speicherort für Home Assistant.

Die Integration custom_components/borg_server spricht diese API an. Ablauf:

1. HA lädt ein Backup hoch -> es landet sofort als Datei in der Warteschlange
   auf der Platte (das gemeinsame Repo kann gerade von einem Client belegt sein).
2. Ein Hintergrund-Thread übernimmt es, sobald das Repo frei ist: Das äußere
   tar und alle inneren ``*.tar.gz`` werden entpackt und als ein Dateibaum per
   ``borg import-tar`` gespeichert (dedupliziert), Name nach Schema mit dem
   Namen des HA-Clients (das eigene HA heißt ``homeassistant``, weitere HAs
   haben eigene Clients mit eigenem Token). Metadaten und Aufbau stehen im
   Archiv-Kommentar. Jedes HA sieht nur seine eigenen Backups.
3. Zum Herunterladen/Wiederherstellen baut die App das Backup wieder
   zusammen (gleiche Dateinamen, innere Archive neu gepackt).
4. Löschen aus Home Assistant blendet ein Backup dort nur aus; gelöscht wird
   ausschließlich nach der Aufbewahrung, die in der App am HA-Client steht.

Verschlüsselte HA-Backups (in HA ist die Verschlüsselung für den Speicherort an)
entschlüsselt die App mit dem beim HA-Client hinterlegten Schlüssel (``hakeys``),
speichert sie entpackt und verschlüsselt sie beim Zurückbauen wieder. Ohne
passenden Schlüssel bleiben die inneren Archive unverändert. Erreichbar nur im internen Netz von Home Assistant und mit dem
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

from ... import buffer, inflow, naming, repo, transfer, util
from ...i18n import tr
from . import hacrypt, hatar

CLIENT = "homeassistant"
COMPRESSION = "auto,zstd,10"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CHUNK = 1024 * 1024
RETRY_SECONDS = 600

_cfg = {"template": lambda: naming.DEFAULT_TEMPLATE, "on_change": lambda: None, "clients": lambda: None,
        "ha_clients": lambda: [CLIENT]}
_busy = {"importing": None}
_uploads = {}
_wake = threading.Event()
_state_lock = threading.Lock()


class AgentError(Exception):
    """Fehler mit HTTP-Status für die API."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def configure(template_fn, on_change, clients_fn, ha_clients_fn=None):
    """Rückrufe der App: Namensschema, Änderung melden, alle Clientnamen, Namen der HA-Clients."""
    _cfg["template"] = template_fn
    _cfg["on_change"] = on_change
    _cfg["clients"] = clients_fn
    _cfg["ha_clients"] = ha_clients_fn or (lambda: [CLIENT])


def is_ha_client(name):
    """Gehört der Client zu einer Home-Assistant-Instanz (Archive im HA-Format)?"""
    return name in _ha_clients()


def _ha_clients():
    return set(_cfg["ha_clients"]()) | {CLIENT}


def _archives():
    return repo.archives(template=_template(), clients=_cfg["clients"]())


def _template():
    return _cfg["template"]()


def check_id(backup_id):
    """Backup-ID prüfen (Zeichen und Länge); liefert sie zurück."""
    if not ID_RE.match(backup_id or ""):
        raise AgentError(400, tr("Ungültige Backup-ID."))
    return backup_id


def _need_disk():
    if not util.is_mounted() or not repo.exists():
        raise AgentError(503, tr("Backup-Platte nicht eingehängt."))



def spool_dir():
    """Ordner der Warteschlange bis 0.4.x (wird weiter übernommen)."""
    return repo.workdir("ha-spool")


def _spool(backup_id, ext):
    return os.path.join(spool_dir(), f"{backup_id}.{ext}")


def _all_blobs():
    b = transfer.get()
    if not b.ready():
        return {}
    return {(m.get("client") or CLIENT, m["backup_id"]): m for m in b.units()
            if m.get("type") == "blob" and m.get("state") == "complete"}


def _blobs(client=CLIENT):
    return {bid: m for (owner, bid), m in _all_blobs().items() if owner == client}


def _legacy_spooled():
    out = {}
    for f in sorted(os.listdir(spool_dir())):
        if f.endswith(".json"):
            bid = f[:-5]
            if os.path.exists(_spool(bid, "tar")):
                out[(CLIENT, bid)] = util.read_json(os.path.join(spool_dir(), f), {}).get("meta", {})
    return out


def _queue():
    out = _legacy_spooled()
    for key, m in _all_blobs().items():
        out[key] = m.get("meta", {})
    return out


def _spooled(client=CLIENT):
    return {bid: meta for (owner, bid), meta in _queue().items() if owner == client}


class _Source:
    """Ein gepuffertes Backup: Datei im alten Ordner (nur ``homeassistant``) oder Einheit im Puffer."""

    def __init__(self, backup_id, client=CLIENT):
        self.backup_id = backup_id
        self.blob = _blobs(client).get(backup_id)
        self.path = None if self.blob or client != CLIENT else _spool(backup_id, "tar")
        if not self.blob and not (self.path and os.path.exists(self.path)):
            raise AgentError(404, tr("Backup nicht gefunden."))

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


def open_queued(backup_id, client=CLIENT):
    """Noch nicht übernommenes Backup als (offene Datei, Größe), sonst None."""
    if backup_id not in _spooled(client):
        return None
    source = _Source(backup_id, client)
    return source.open(), source.size


def _deletions_file():
    return os.path.join(repo.workdir(), "ha-delete.json")


def _deletions():
    return util.read_json(_deletions_file(), [])


def _set_deletions(names):
    util.write_json(_deletions_file(), sorted(set(names)))


def _mark_for_deletion(archive_name):
    _set_deletions(_deletions() + [archive_name])


def _hidden_file():
    return os.path.join(repo.workdir(), "ha-hidden.json")


def _hidden():
    return {tuple(k) for k in util.read_json(_hidden_file(), [])}


def _hide(client, backup_id):
    util.write_json(_hidden_file(), sorted(_hidden() | {(client, backup_id)}))


def _unhide(client, backup_id):
    if (client, backup_id) in _hidden():
        util.write_json(_hidden_file(), sorted(_hidden() - {(client, backup_id)}))


def _remove_legacy_spool_files(backup_id):
    removed = False
    for ext in ("tar", "json"):
        if os.path.exists(_spool(backup_id, ext)):
            os.unlink(_spool(backup_id, ext))
            removed = True
    return removed



def _all_archived():
    if not repo.exists():
        return {}
    gone = set(_deletions())
    owners = _ha_clients()
    out = {}
    for a in _archives():
        if a.get("client") not in owners or a["checkpoint"] or a["name"] in gone:
            continue
        info = hatar.decode_comment(a.get("comment"))
        if info and info.get("meta", {}).get("backup_id"):
            out[(a["client"], info["meta"]["backup_id"])] = (a["name"], info)
    return out


def _archived(client=CLIENT):
    return {bid: v for (owner, bid), v in _all_archived().items() if owner == client}


def list_backups(client=CLIENT):
    """Backups eines HA-Clients (im Repo und noch gepuffert), älteste zuerst; in HA gelöschte fehlen."""
    _need_disk()
    items = {bid: info["meta"] for bid, (_, info) in _archived(client).items()}
    items.update(_spooled(client))
    hidden = {bid for owner, bid in _hidden() if owner == client}
    return sorted((m for bid, m in items.items() if bid not in hidden), key=lambda m: m.get("date") or "")


def get_backup(backup_id, client=CLIENT):
    """Metadaten eines Backups dieses HA-Clients; 404, wenn es ihm nicht gehört."""
    check_id(backup_id)
    for m in list_backups(client):
        if m.get("backup_id") == backup_id:
            return m
    raise AgentError(404, tr("Backup nicht gefunden."))


def delete_backup(backup_id, client=CLIENT):
    """Backup in Home Assistant ausblenden; im Repo bleibt es, bis die Aufbewahrung der App es löscht."""
    check_id(backup_id)
    _need_disk()
    with _state_lock:
        if not any(m.get("backup_id") == backup_id for m in list_backups(client)):
            raise AgentError(404, tr("Backup nicht gefunden."))
        _hide(client, backup_id)
    util.log.info(f"[{client}] HA-Backup {backup_id} in Home Assistant gelöscht: ausgeblendet, "
                  "im Repo bleibt es bis zur Aufbewahrung der App.")


def upload(backup_id, meta, read, length, client=CLIENT):
    """Tar-Stream in die Warteschlange schreiben (die Übernahme folgt im Hintergrund)."""
    check_id(backup_id)
    _need_disk()
    buf = transfer.get()
    if not buf.ready():
        raise AgentError(503, tr("Puffer nicht bereit."))
    key = (client, backup_id)
    uid = f"ha-{client}-{backup_id}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
    writer = buffer.BlobWriter(buf, uid, {"backup_id": backup_id, "client": client},
                               on_wait=lambda: util.log.info(f"[{client}] HA-Backup {backup_id}: Puffer voll, warte auf Platz ..."))
    _uploads[key] = {"since": util.iso(util.now()), "bytes": 0, "size": length or meta.get("size")}
    _cfg["on_change"]()
    received = _receive_into(writer, key, read, length)
    with _state_lock:
        _replace_earlier_version(buf, key, uid, writer, meta)
        _unhide(client, backup_id)
    buf.close()
    _uploads.pop(key, None)
    util.log.info(f"[{client}] HA-Backup {backup_id} angenommen ({received / 2**20:.0f} MiB, im Puffer), Übernahme ins Repo folgt.")
    _wake.set()
    return received


def _receive_into(writer, key, read, length):
    received = 0
    try:
        for chunk in read():
            writer.write(chunk)
            received += len(chunk)
            _uploads[key]["bytes"] = received
        if length is not None and received != length:
            raise AgentError(400, tr("Unvollständig: {received} von {length} Bytes.", received=received, length=length))
    except buffer.BufferFull as e:
        _abort_upload(writer, key)
        raise AgentError(507, tr("Puffer voll (20 GiB), das Repo war zu lange belegt.")) from e
    except AgentError:
        _abort_upload(writer, key)
        raise
    except (ConnectionError, OSError) as e:
        _abort_upload(writer, key)
        raise AgentError(500, tr("Übertragung abgebrochen: {error}", error=e)) from e
    return received


def _abort_upload(writer, key):
    writer.abort()
    _uploads.pop(key, None)


def _replace_earlier_version(buf, key, uid, writer, meta):
    client, backup_id = key
    earlier_blob = _blobs(client).get(backup_id)
    archived = _archived(client).get(backup_id)
    if archived:
        _mark_for_deletion(archived[0])
    writer.finish({"meta": meta, "received": util.iso(util.now())})
    if earlier_blob and earlier_blob["uid"] != uid:
        buf.remove_unit(earlier_blob["uid"])
    if client == CLIENT:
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


def _import(backup_id, client=CLIENT):
    meta = _spooled(client).get(backup_id) or {}
    when = util.parse_time(meta.get("date")) or util.now()
    names = [a["name"] for a in _archives()]
    template = _template()
    counter = naming.counter_for(template, client, names, _cfg["clients"]())
    name = naming.unique_name(template, client, when, set(names), counter=counter)
    src = _Source(backup_id, client).open()
    keyring = hacrypt.keyring_for(client)
    lay = hatar.layout(src, keyring)
    _warn_if_stored_encrypted(client, backup_id, lay, keyring)
    comment = hatar.encode_comment(meta, lay)
    stamp = when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + "+00:00"
    errors = {}
    rd, wr = os.pipe()

    def producer():
        try:
            with os.fdopen(wr, "wb") as w, tarfile.open(fileobj=w, mode="w|", format=tarfile.PAX_FORMAT) as out:
                hatar.flatten(src, lay, out, keyring)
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
        raise RuntimeError(tr("Übernahme fehlgeschlagen: {err}", err=err))
    return name


def _warn_if_stored_encrypted(client, backup_id, lay, keyring):
    if not hatar.stored_encrypted(lay):
        return
    reason = tr("kein passender Schlüssel hinterlegt") if keyring else tr("kein Schlüssel hinterlegt")
    util.log.warning(f"[{client}] HA-Backup {backup_id} ist verschlüsselt, {reason}: "
                     f"wird unverändert gespeichert (ohne Deduplizierung).")


def rebuild(backup_id, dest, client=CLIENT):
    """Backup dieses HA-Clients aus dem Repo wieder als HA-Backup-tar nach ``dest`` schreiben."""
    archived = _archived(client).get(backup_id)
    if not archived:
        raise AgentError(404, tr("Backup nicht gefunden."))
    name, info = archived
    return rebuild_archive(name, info, dest, client)


def _keyring_for_rebuild(info, client):
    keyring = hacrypt.keyring_for(client)
    if any(not keyring.has(key) for key in hatar.key_fingerprints(info["layout"])):
        raise AgentError(409, tr("Dieses Backup kam verschlüsselt an; der HA-Backup-Schlüssel, mit dem es verschlüsselt war, ist beim Client „{client}“ nicht mehr hinterlegt.", client=client))
    return keyring


def rebuild_archive(name, info, dest, client=CLIENT, new_key=None):
    """Archiv ``name`` (HA-Format, ``info`` aus dem Kommentar) des HA-Clients ``client`` als HA-Backup-tar nach ``dest``.

    Kam das Backup verschlüsselt an, wird es mit demselben Schlüssel wieder verschlüsselt, mit
    ``new_key`` stattdessen mit diesem neuen Schlüssel.
    """
    keyring = hacrypt.NewKeyRing(new_key) if new_key else _keyring_for_rebuild(info, client)
    tmpdir = repo.workdir("tmp", f"rebuild-{secrets.token_hex(6)}")
    try:
        with repo.gate.read():
            proc = subprocess.Popen(util.borg_ro(["export-tar", f"{repo.REPO}::{name}", "-"]),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=util.borg_ro_env())
            exported = tarfile.open(fileobj=proc.stdout, mode="r|")
            with tarfile.open(dest, mode="w", format=tarfile.PAX_FORMAT) as out:
                try:
                    hatar.rebuild_into(info["layout"], exported, out, os.path.join(tmpdir, "inner"), keyring)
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
    for key in list(_queue()):
        if retry_after.get(key, 0) > time.time():
            continue
        client, backup_id = key
        try:
            _import_queued(backup_id, client)
            imported = True
            retry_after.pop(key, None)
        except Exception as e:
            retry_after[key] = time.time() + RETRY_SECONDS
            util.log.warning(f"[{client}] HA-Backup {backup_id}: {e}")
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


def _import_queued(backup_id, client=CLIENT):
    _busy["importing"] = {"backup_id": backup_id, "client": client, "since": util.iso(util.now()), "waiting": False}
    _cfg["on_change"]()
    try:
        _wait_while_client_writes_directly()
        with repo.write_lock:
            source = _Source(backup_id, client)
            name = _import(backup_id, client)
    finally:
        _busy["importing"] = None
    repo.invalidate()
    inflow.record(source.size)
    with _state_lock:
        _settle_after_import(backup_id, client, source, name)
    util.log.info(f"[{client}] HA-Backup {backup_id} entpackt im Repo gesichert: {name}")


def _settle_after_import(backup_id, client, source, name):
    queued_now = _Source(backup_id, client) if backup_id in _spooled(client) else None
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
    """Laufende Uploads von Home Assistant (Client, Menge, Gesamtgröße, seit wann)."""
    return [dict(v, client=client, backup_id=bid) for (client, bid), v in list(_uploads.items())]


def _summary(archived_infos, pending_metas):
    metas = [info["meta"] for info in archived_infos] + pending_metas
    return {"backups": len(metas), "pending": len(pending_metas),
            "stored_encrypted": sum(1 for info in archived_infos if hatar.stored_encrypted(info.get("layout") or [])),
            "last_backup": max((m.get("date") for m in metas if m.get("date")), default=None),
            "size": sum(m.get("size") or 0 for m in metas)}


def status():
    """Kurzübersicht für Oberfläche und MQTT: alle HA-Clients zusammen und je Client (``per_client``)."""
    if not util.is_mounted() or not repo.exists():
        return {"enabled": True, "backups": 0, "pending": 0, "last_backup": None, "size": 0, "per_client": {}}
    try:
        arch = _all_archived()
        pending = _queue()
    except (repo.RepoError, OSError) as e:
        return {"enabled": True, "error": str(e), "per_client": {}}
    per_client = {}
    for client in sorted({c for c, _ in arch} | {c for c, _ in pending} | _ha_clients()):
        per_client[client] = _summary([info for (c, _), (_, info) in arch.items() if c == client],
                                      [m for (c, _), m in pending.items() if c == client])
    total = _summary([info for _, info in arch.values()], list(pending.values()))
    return {"enabled": True, **total, "importing": _busy["importing"], "receiving": receiving(),
            "per_client": per_client}


def wake():
    """Warteschlange bald abarbeiten."""
    _wake.set()
