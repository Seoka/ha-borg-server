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

import base64
import copy
import datetime as dt
import hmac
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import buffer, identity, naming, repo, supervisor, transfer, util

PORT = int(os.environ.get("HA_AGENT_PORT", "8775"))
CLIENT = "homeassistant"
TOKEN_FILE = os.path.join(util.DATA_DIR, "ha_agent_token")
COMPRESSION = "auto,zstd,10"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
INTERNAL_NET = ipaddress.ip_network("172.30.32.0/23")
CHUNK = 1024 * 1024
MAX_META = 256 * 1024
COMMENT_PREFIX = "ha1:"
RETRY_SECONDS = 600
TAR_EXTS = (".tar.gz", ".tgz", ".tar")

_cfg = {"template": lambda: naming.DEFAULT_TEMPLATE, "on_change": lambda: None, "clients": lambda: None,
        "lan": lambda: (False, [])}
_busy = {"importing": None}
_uploads = {}       # laufende Uploads von Home Assistant: id -> {since, bytes, size}
_wake = threading.Event()
_state_lock = threading.Lock()


class AgentError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def configure(template_fn, on_change, clients_fn, lan_fn=None):
    _cfg["template"] = template_fn
    _cfg["on_change"] = on_change
    _cfg["clients"] = clients_fn
    if lan_fn:
        _cfg["lan"] = lan_fn


def address_allowed(addr):
    """Internes Netz von Home Assistant immer; sonst nur mit Freigabe „HA im LAN“ (optional nur aus Netzen)."""
    ip = ipaddress.ip_address(addr)
    if ip in INTERNAL_NET:
        return True
    enabled, nets = _cfg["lan"]()
    return bool(enabled) and (not nets or any(ip in n for n in nets))


def _archives():
    return repo.archives(template=_template(), clients=_cfg["clients"]())


def _template():
    return _cfg["template"]()


def token():
    if not os.path.exists(TOKEN_FILE):
        util.write_json(TOKEN_FILE, {"token": secrets.token_urlsafe(32)})
        try:
            identity.save()
        except OSError as e:
            util.log.warning(f"Token nicht auf die Platte gespiegelt: {e}")
    return util.read_json(TOKEN_FILE, {})["token"]


def check_id(backup_id):
    if not ID_RE.match(backup_id or ""):
        raise AgentError(400, "Ungültige Backup-ID.")
    return backup_id


def _need_disk():
    if not util.is_mounted() or not repo.exists():
        raise AgentError(503, "Backup-Platte nicht eingehängt.")


# Warteschlange und Löschliste ----------------------------------------------------

def spool_dir():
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
            for ext in ("tar", "json"):
                if os.path.exists(_spool(self.backup_id, ext)):
                    os.unlink(_spool(self.backup_id, ext))


def _deletions_file():
    return os.path.join(repo.workdir(), "ha-delete.json")


def _deletions():
    return util.read_json(_deletions_file(), [])


def _set_deletions(names):
    util.write_json(_deletions_file(), sorted(set(names)))


# Archive im Repo -----------------------------------------------------------------

def decode_comment(comment):
    if not comment or not comment.startswith(COMMENT_PREFIX):
        return None
    try:
        return json.loads(base64.b64decode(comment[len(COMMENT_PREFIX):]))
    except ValueError:
        return None


def _archived():
    """Im Repo: {backup_id: (archivname, info)}; zum Löschen vorgemerkte fehlen."""
    if not repo.exists():
        return {}
    gone = set(_deletions())
    out = {}
    for a in _archives():
        if a.get("client") != CLIENT or a["checkpoint"] or a["name"] in gone:
            continue
        info = decode_comment(a.get("comment"))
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
    found = False
    with _state_lock:
        for ext in ("tar", "json"):
            if os.path.exists(_spool(backup_id, ext)):
                os.unlink(_spool(backup_id, ext))
                found = True
        blob = _blobs().get(backup_id)
        if blob:
            transfer.get().remove_unit(blob["uid"])
            found = True
        arch = _archived().get(backup_id)
        if arch:
            _set_deletions(_deletions() + [arch[0]])
            found = True
    if not found:
        raise AgentError(404, "Backup nicht gefunden.")
    util.log.info(f"HA-Backup {backup_id} gelöscht (im Repo zum Löschen vorgemerkt).")
    _wake.set()


def upload(backup_id, meta, read, length):
    """Tar-Stream in die Warteschlange schreiben (die Übernahme folgt im Hintergrund)."""
    check_id(backup_id)
    _need_disk()
    b = transfer.get()
    if not b.ready():
        raise AgentError(503, "Puffer nicht bereit.")
    uid = f"ha-{backup_id}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
    w = buffer.BlobWriter(b, uid, {"backup_id": backup_id},
                          on_wait=lambda: util.log.info(f"HA-Backup {backup_id}: Puffer voll, warte auf Platz ..."))
    received = 0
    _uploads[backup_id] = {"since": util.iso(util.now()), "bytes": 0, "size": length or meta.get("size")}
    _cfg["on_change"]()
    try:
        for chunk in read():
            w.write(chunk)
            received += len(chunk)
            _uploads[backup_id]["bytes"] = received
        if length is not None and received != length:
            raise AgentError(400, f"Unvollständig: {received} von {length} Bytes.")
    except buffer.BufferFull as e:
        w.abort()
        _uploads.pop(backup_id, None)
        raise AgentError(507, "Puffer voll (20 GiB), das Repo war zu lange belegt.") from e
    except AgentError:
        w.abort()
        _uploads.pop(backup_id, None)
        raise
    except (ConnectionError, OSError) as e:
        w.abort()
        _uploads.pop(backup_id, None)
        raise AgentError(500, f"Übertragung abgebrochen: {e}") from e
    with _state_lock:
        old = _blobs().get(backup_id)
        arch = _archived().get(backup_id)
        if arch:   # erneut hochgeladen: altes Archiv ersetzen
            _set_deletions(_deletions() + [arch[0]])
        w.finish({"meta": meta, "received": util.iso(util.now())})
        if old and old["uid"] != uid:
            b.remove_unit(old["uid"])
        for ext in ("tar", "json"):       # alte Fassung im früheren Ordner
            if os.path.exists(_spool(backup_id, ext)):
                os.unlink(_spool(backup_id, ext))
    b.close()
    _uploads.pop(backup_id, None)
    util.log.info(f"HA-Backup {backup_id} angenommen ({received / 2**20:.0f} MiB, im Puffer), Übernahme ins Repo folgt.")
    _wake.set()
    return received


# Entpacken und Zusammenbauen -----------------------------------------------------------

def _plain(name):
    return name[2:] if name.startswith("./") else name


def _split(name):
    base = _plain(name)
    for ext in TAR_EXTS:
        if base.endswith(ext):
            return base[: -len(ext)], ext
    return base, ""


def _open_inner(outer, member):
    """Inneres tar als Stream öffnen; (None, None), wenn es keins ist (z. B. verschlüsselt)."""
    try:
        t = tarfile.open(fileobj=outer.extractfile(member), mode="r|*")
        return t, t.next()
    except (tarfile.TarError, OSError, EOFError, ValueError):
        return None, None


def _tar(src):
    """Äußeres tar öffnen: Pfad oder geöffnete Datei."""
    if isinstance(src, str):
        return tarfile.open(src, mode="r:")
    src.seek(0)
    return tarfile.open(fileobj=src, mode="r:")


def layout(src):
    """Aufbau des HA-Backups: äußere Einträge, welche davon entpackbare tars sind."""
    out = []
    with _tar(src) as outer:
        for m in outer:
            e = {"name": m.name, "mode": m.mode, "mtime": m.mtime, "uid": m.uid, "gid": m.gid,
                 "uname": m.uname, "gname": m.gname}
            stem, ext = _split(m.name)
            if m.isdir():
                e["kind"] = "dir"
            elif m.isfile() and ext:
                inner, first = _open_inner(outer, m)
                if inner is not None:
                    e.update(kind="tar", dir=stem, gzip=ext != ".tar",
                             dot=bool(first and (first.name == "." or first.name.startswith("./"))))
                    inner.close()
                else:
                    e.update(kind="file", path=f"_raw/{stem}{ext}")
            elif m.isfile():
                e.update(kind="file", path=stem)
            else:
                continue
            out.append(e)
    return out


def flatten(src, lay, out):
    """Äußeres und innere tars als einen Dateibaum in das tar ``out`` schreiben."""
    by_name = {e["name"]: e for e in lay}
    with _tar(src) as outer:
        for m in outer:
            e = by_name.get(m.name)
            if not e or e["kind"] == "dir":
                continue
            if e["kind"] == "file":
                n = copy.copy(m)
                n.name = e["path"]
                out.addfile(n, outer.extractfile(m))
                continue
            inner, im = _open_inner(outer, m)
            if inner is None:
                raise RuntimeError(f"{m.name} lässt sich nicht mehr öffnen.")
            prefix = e["dir"] + "/"
            while im is not None:
                rel = _plain(im.name)
                if rel not in (".", ""):
                    n = copy.copy(im)
                    n.name = prefix + rel
                    if im.islnk():
                        n.linkname = prefix + _plain(im.linkname)
                    out.addfile(n, inner.extractfile(im) if im.isfile() else None)
                im = inner.next()
            inner.close()


def _clients_writing():
    """Ein Client schreibt direkt ins Repo und hält es (Puffer voll oder kein Puffer)."""
    return any(v.get("state") in ("verbunden", "sichert") and v.get("mode") != "puffer"
               for v in repo.sessions().values())


def _wait_for_clients():
    """Solange ein Client schreibt, als „wartet“ melden statt als „sichert“."""
    while _clients_writing():
        if not _busy["importing"]["waiting"]:
            _busy["importing"]["waiting"] = True
            _cfg["on_change"]()
        time.sleep(10)
    if _busy["importing"]["waiting"]:
        _busy["importing"]["waiting"] = False
        _busy["importing"]["since"] = util.iso(util.now())
        _cfg["on_change"]()


def _import(backup_id):
    meta = _spooled().get(backup_id) or {}
    when = util.parse_time(meta.get("date")) or util.now()
    names = [a["name"] for a in _archives()]
    tpl = _template()
    counter = naming.next_counter(tpl, CLIENT, names, _cfg["clients"]()) if naming.uses_counter(tpl) else None
    name = naming.unique_name(tpl, CLIENT, when, set(names), counter=counter)
    src = _Source(backup_id).open()
    lay = layout(src)
    comment = COMMENT_PREFIX + base64.b64encode(json.dumps(
        {"meta": meta, "layout": lay}, separators=(",", ":")).encode()).decode()
    stamp = when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + "+00:00"
    errors = {}
    rd, wr = os.pipe()

    def producer():
        try:
            with os.fdopen(wr, "wb") as w, tarfile.open(fileobj=w, mode="w|", format=tarfile.PAX_FORMAT) as out:
                flatten(src, lay, out)
        except Exception as e:  # noqa: BLE001 - an den Importer melden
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
    arch = _archived().get(backup_id)
    if not arch:
        raise AgentError(404, "Backup nicht gefunden.")
    name, info = arch
    tmpdir = repo.workdir("tmp", f"rebuild-{backup_id}-{secrets.token_hex(4)}")
    try:
        with repo.gate.read():
            proc = subprocess.Popen(util.borg_ro(["export-tar", f"{repo.REPO}::{name}", "-"]),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=util.borg_ro_env())
            members = tarfile.open(fileobj=proc.stdout, mode="r|")
            pending = members.next()
            with tarfile.open(dest, mode="w", format=tarfile.PAX_FORMAT) as out:
                for e in info["layout"]:
                    ti = tarfile.TarInfo(e["name"])
                    for k in ("mode", "mtime", "uid", "gid", "uname", "gname"):
                        setattr(ti, k, e[k])
                    if e["kind"] == "dir":
                        ti.type = tarfile.DIRTYPE
                        out.addfile(ti)
                        continue
                    if e["kind"] == "file":
                        if pending is None or pending.name.rstrip("/") != e["path"]:
                            raise AgentError(500, f"Archiv passt nicht zum Aufbau ({e['path']}).")
                        ti.size = pending.size
                        out.addfile(ti, members.extractfile(pending))
                        pending = members.next()
                        continue
                    inner_path = os.path.join(tmpdir, "inner")
                    prefix = e["dir"] + "/"
                    dot = "./" if e.get("dot") else ""
                    kw = {"compresslevel": 6} if e["gzip"] else {}
                    with tarfile.open(inner_path, mode="w:gz" if e["gzip"] else "w",
                                      format=tarfile.PAX_FORMAT, **kw) as it:
                        if dot:     # HA legt „.“ als ersten Eintrag an; beim Entpacken nicht gespeichert
                            root = tarfile.TarInfo(".")
                            root.type, root.mode, root.mtime = tarfile.DIRTYPE, 0o755, e["mtime"]
                            it.addfile(root)
                        while pending is not None and pending.name.startswith(prefix):
                            n = copy.copy(pending)
                            n.name = dot + pending.name[len(prefix):]
                            if pending.islnk() and pending.linkname.startswith(prefix):
                                n.linkname = dot + pending.linkname[len(prefix):]
                            it.addfile(n, members.extractfile(pending) if pending.isfile() else None)
                            pending = members.next()
                    ti.size = os.path.getsize(inner_path)
                    with open(inner_path, "rb") as f:
                        out.addfile(ti, f)
                    os.unlink(inner_path)
            members.close()
            proc.stdout.close()
            proc.wait()
            if proc.returncode not in (0, 1):
                raise AgentError(500, f"export-tar: {proc.stderr.read().decode(errors='replace')[-300:]}")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return dest


# Hintergrund: übernehmen und löschen ----------------------------------------------------

def _process(failed):
    changed = False
    for name in _deletions():
        with repo.write_lock:
            r = repo.write(["delete", f"{repo.REPO}::{name}"], timeout=6 * 3600)
        if r.returncode == 0 or "does not exist" in (r.stdout + r.stderr):
            with _state_lock:
                _set_deletions([n for n in _deletions() if n != name])
            util.log.info(f"HA-Archiv {name} gelöscht.")
            changed = True
        else:
            util.log.warning(f"HA-Archiv {name} löschen: {repo.short_error(r)}")
    for bid in list(_spooled()):
        if failed.get(bid, 0) > time.time():
            continue
        try:
            _busy["importing"] = {"backup_id": bid, "since": util.iso(util.now()), "waiting": False}
            _cfg["on_change"]()
            try:
                _wait_for_clients()
                with repo.write_lock:
                    source = _Source(bid)
                    name = _import(bid)
            finally:
                _busy["importing"] = None
            repo.invalidate()
            with _state_lock:
                still = _Source(bid) if bid in _spooled() else None
                if still is not None and (still.blob or {}).get("uid") == (source.blob or {}).get("uid"):
                    still.drop()
                elif still is None:   # während der Übernahme in HA gelöscht
                    _set_deletions(_deletions() + [name])
                    _wake.set()
                else:                 # während der Übernahme neu hochgeladen: neue Fassung folgt
                    _set_deletions(_deletions() + [name])
            util.log.info(f"HA-Backup {bid} entpackt im Repo gesichert: {name}")
            changed = True
            failed.pop(bid, None)
        except Exception as e:  # noqa: BLE001 - später erneut versuchen
            failed[bid] = time.time() + RETRY_SECONDS
            util.log.warning(f"HA-Backup {bid}: {e}")
    return changed


def worker():
    failed = {}
    while True:
        if util.is_mounted() and repo.exists():
            try:
                if _process(failed):
                    repo.invalidate()
                    _cfg["on_change"]()
            except Exception as e:  # noqa: BLE001 - Thread am Leben halten
                util.log.warning(f"HA-Warteschlange: {e}")
        _wake.wait(RETRY_SECONDS)
        _wake.clear()


def receiving():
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
            "receiving": [dict(v, backup_id=k) for k, v in list(_uploads.items())]}


def announce():
    """Zugang per Supervisor-Erkennung an Home Assistant geben."""
    host = supervisor.self_info().get("hostname")
    if not host:
        return
    res = supervisor.api("/discovery", method="POST", body={
        "service": "borg_server",
        "config": {"host": host, "port": PORT, "token": token()},
    })
    if res is not None:
        util.log.info("Home Assistant über den Backup-Speicherort informiert (Erkennung).")


# HTTP ----------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "BorgServerAgent"

    def log_message(self, fmt, *args):
        pass

    def _json(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _auth(self):
        if not util.TEST_MODE:
            try:
                if not address_allowed(self.client_address[0]):
                    raise AgentError(403, "Nur im internen Netz von Home Assistant (oder mit Freigabe „HA im LAN“).")
            except ValueError as e:
                raise AgentError(403, "Unbekannte Adresse.") from e
        got = self.headers.get("Authorization", "")
        if not hmac.compare_digest(got.encode(), f"Bearer {token()}".encode()):
            raise AgentError(401, "Token fehlt oder ist falsch.")

    def _body_reader(self):
        """Liefert eine Funktion, die den Body in Stücken liest (Content-Length oder chunked)."""
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            def chunked():
                while True:
                    line = self.rfile.readline(1024).strip()
                    size = int(line.split(b";")[0], 16)
                    if size == 0:
                        while self.rfile.readline(1024).strip():
                            pass
                        return
                    left = size
                    while left:
                        part = self.rfile.read(min(CHUNK, left))
                        if not part:
                            raise ConnectionError("Verbindung abgebrochen")
                        left -= len(part)
                        yield part
                    self.rfile.readline(8)
            return chunked, None
        length = int(self.headers.get("Content-Length") or 0)

        def fixed():
            left = length
            while left:
                part = self.rfile.read(min(CHUNK, left))
                if not part:
                    raise ConnectionError("Verbindung abgebrochen")
                left -= len(part)
                yield part
        return fixed, length

    def _send_stream(self, f, size):
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-tar")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            shutil.copyfileobj(f, self.wfile, CHUNK)
        finally:
            f.close()

    def _send_file(self, path, delete_after=False):
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-tar")
            self.send_header("Content-Length", str(os.path.getsize(path)))
            self.end_headers()
            with open(path, "rb") as f:
                shutil.copyfileobj(f, self.wfile, CHUNK)
        finally:
            if delete_after and os.path.exists(path):
                os.unlink(path)

    def _route(self, method):
        try:
            self._auth()
            parts = [p for p in self.path.split("?")[0].strip("/").split("/") if p]
            if parts[:2] != ["api", "ha"]:
                raise AgentError(404, "Unbekannt.")
            parts = parts[2:]
            if method == "GET" and parts == ["info"]:
                ok = util.is_mounted() and repo.exists()
                st = os.statvfs(util.MOUNT_POINT) if ok else None
                return self._json(200, {"ok": ok, "version": os.environ.get("APP_VERSION", "dev"),
                                        "free": st.f_bavail * st.f_frsize if st else None})
            if method == "GET" and parts == ["backups"]:
                return self._json(200, {"backups": list_backups()})
            if len(parts) == 2 and parts[0] == "backups":
                bid = check_id(parts[1])
                if method == "GET":
                    return self._json(200, get_backup(bid))
                if method == "DELETE":
                    delete_backup(bid)
                    return self._json(200, {"ok": True})
                if method == "PUT":
                    raw = self.headers.get("X-Backup-Metadata", "")
                    if not raw or len(raw) > MAX_META:
                        raise AgentError(400, "Metadaten fehlen.")
                    try:
                        meta = json.loads(base64.b64decode(raw))
                    except (ValueError, json.JSONDecodeError) as e:
                        raise AgentError(400, "Metadaten ungültig.") from e
                    if meta.get("backup_id") != bid:
                        raise AgentError(400, "Backup-ID passt nicht zu den Metadaten.")
                    read, length = self._body_reader()
                    n = upload(bid, meta, read, length)
                    return self._json(200, {"ok": True, "bytes": n})
            if len(parts) == 3 and parts[0] == "backups" and parts[2] == "download" and method == "GET":
                bid = check_id(parts[1])
                get_backup(bid)
                if bid in _spooled():
                    src = _Source(bid)
                    return self._send_stream(src.open(), src.size)
                dest = os.path.join(repo.workdir("tmp"), f"ha-{bid}-{secrets.token_hex(4)}.tar")
                rebuild(bid, dest)
                return self._send_file(dest, delete_after=True)
            raise AgentError(404, "Unbekannt.")
        except AgentError as e:
            self.close_connection = method in ("PUT",)
            return self._json(e.status, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            util.log.warning(f"HA-Agent {method} {self.path}: {e}")
            self.close_connection = True
            return self._json(500, {"error": str(e)})

    def do_GET(self):
        self._route("GET")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")


def serve():
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True, name="ha-agent").start()
    threading.Thread(target=worker, daemon=True, name="ha-worker").start()
    util.log.info(f"Backup-Speicherort für Home Assistant bereit (interner Port {PORT}).")
    return srv


def wake():
    _wake.set()
