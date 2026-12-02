# SPDX-License-Identifier: GPL-3.0-or-later
"""Puffer der App: anlegen, Belegung anzeigen und gepufferte Client-Stände ins Repo übertragen.

Die Übertragung läuft je Client, sobald keine Sitzung dieses Clients mehr
schreibt (Client-Sperre frei) und das Repo frei ist (``repo.write_lock`` und
die Borg-Sperre); die eigentliche Arbeit macht ``borgsrv.merge`` als borg.
"""

import fcntl
import json
import os
import threading

from . import buffer, repo, util

ENV_SIZE = int(os.environ.get("BUFFER_SIZE") or 0)          # nur für Tests
EXTENT = int(os.environ.get("BUFFER_EXTENT") or buffer.DEFAULT_EXTENT)
INTERVAL = 10
MIN_EXTENTS = 4
SHARE_PERCENT = 20      # höchstens 20 % des freien Platzes (inklusive des Puffers selbst)

_state = {"client": None, "since": None}
_wake = threading.Event()
_last_error = {}
_cfg = {"gib": lambda: 20, "on_resized": lambda: None}


def configure(gib_fn, on_resized):
    _cfg["gib"] = gib_fn
    _cfg["on_resized"] = on_resized


def get():
    """Puffer in der angelegten Größe (sonst der gewünschten)."""
    return buffer.Buffer.existing(repo.WORK) or buffer.Buffer(repo.WORK, wanted()[0], EXTENT)


def config():
    return get().config()


def wanted(current=None):
    """(Größe, Grund): eingestellte Größe, aber höchstens SHARE_PERCENT des freien Platzes."""
    want = ENV_SIZE or int(_cfg["gib"]()) * 2**30
    if current is None:
        cur = buffer.Buffer.existing(repo.WORK)
        current = os.path.getsize(cur.path) if cur else 0
    try:
        st = os.statvfs(util.MOUNT_POINT)
        cap = (st.f_bavail * st.f_frsize + current) * SHARE_PERCENT // 100
    except OSError:
        cap = want
    size = min(want, cap)
    size -= size % EXTENT
    return size, ("begrenzt auf 20 % des freien Platzes" if cap < want else None)


def _empty(b):
    return not b.units()


def _create(b):
    try:
        created = b.ensure()
    except (OSError, buffer.BufferError_) as e:
        util.log.warning(f"Puffer: {e}")
        try:
            os.unlink(b.path + ".new")
        except OSError:
            pass
        return False
    if created:
        util.log.info(f"Puffer angelegt: {b.size / 2**30:.1f} GiB am Stück ({b.path}).")
    return created


def prepare():
    """Puffer anlegen (einmalig am Stück) und Reste eines Neustarts aufräumen."""
    cur = buffer.Buffer.existing(repo.WORK)
    for m in (cur.units() if cur else []):
        if m.get("type") == "blob" and m.get("state") != "complete":
            util.log.info(f"Puffer: unvollständiges HA-Backup {m.get('backup_id')} verworfen.")
            cur.remove_unit(m["uid"])
    size, _ = wanted()
    if size < MIN_EXTENTS * EXTENT:
        util.log.warning(f"Kein Platz für den Puffer ({size / 2**20:.0f} MiB); Clients schreiben direkt ins Repo.")
        return
    if cur and (cur.size != size or cur.extent != EXTENT) and not _empty(cur):
        util.log.info("Puffer: neue Größe gilt, sobald er leer ist.")
        cur.ensure_files()
        return
    _create(buffer.Buffer(repo.WORK, size, EXTENT))


def maybe_resize():
    """Geänderte Größe anwenden, sobald der Puffer leer ist und keine Sitzung liest."""
    cur = buffer.Buffer.existing(repo.WORK)
    if not cur:
        return
    size, _ = wanted(os.path.getsize(cur.path))
    if size == cur.size or size < MIN_EXTENTS * EXTENT or not _empty(cur):
        return
    try:
        with buffer.flocked(cur.gate_path, fcntl.LOCK_EX, timeout=0):
            if not _empty(cur):
                return
            if _create(buffer.Buffer(repo.WORK, size, EXTENT)):
                util.log.info(f"Puffergröße geändert: {size / 2**30:.1f} GiB.")
                _cfg["on_resized"]()
    except TimeoutError:
        return


def status():
    """Belegung und je Client, was noch nicht im Repo ist."""
    b = get()
    if not b.ready():
        return {"size": 0, "used": 0, "wanted": wanted()[0], "limit": None, "clients": {}, "transferring": None}
    u = b.usage()
    pend = buffer.pending_summary(b)
    pend.pop("_extents", None)
    want, why = wanted(os.path.getsize(b.path))
    return {"size": u["size"], "used": u["used"], "wanted": want, "limit": why, "clients": pend,
            "transferring": dict(_state)["client"], "errors": dict(_last_error)}


def transferring():
    return _state["client"]


def wake():
    _wake.set()


def run_once(on_change):
    b = get()
    if not b.ready():
        return
    clients = sorted({m["client"] for m in b.units() if m.get("type") == "session"})
    for c in clients:
        try:
            with buffer.flocked(b.client_lock(c), timeout=0):
                metas = [m for m in b.units() if m.get("type") == "session" and m.get("client") == c]
                if not any(m.get("commits", 0) for m in metas):
                    for m in metas:
                        b.remove_unit(m["uid"])
                    continue
                _state.update(client=c, since=util.iso(util.now()))
                on_change()
                with repo.write_lock:
                    r = util.run(["su-exec", util.BORG_USER, "python3", "-m", "borgsrv.merge", "--client", c,
                                  "--config", repo.SERVE_CONFIG],
                                 env={**util.borg_env(), "PYTHONPATH": util.APP_DIR}, timeout=24 * 3600)
                repo.invalidate()
                if r.returncode == 0:
                    res = json.loads(r.stdout.strip().splitlines()[-1])
                    _last_error.pop(c, None)
                    if res.get("units"):
                        util.log.info(f"Puffer → Repo: {c}, {len(res['archives'])} Archiv(e), "
                                      f"{res['bytes'] / 2**30:.1f} GiB übertragen ({', '.join(res['archives'])}).")
                else:
                    msg = repo.short_error(r)
                    if _last_error.get(c) != msg:
                        util.log.warning(f"Puffer → Repo für {c} fehlgeschlagen: {msg}")
                    _last_error[c] = msg
        except TimeoutError:
            continue        # dieser Client sichert gerade, später
        finally:
            if _state["client"] == c:
                _state.update(client=None, since=None)
                on_change()
    b.close()


def drain(on_change=lambda: None, timeout=900):
    """Alles Gepufferte übertragen (z. B. vor dem Umbenennen); False, wenn noch Sitzungen schreiben."""
    import time
    end = time.monotonic() + timeout
    while True:
        run_once(on_change)
        b = get()
        left = [m for m in b.units() if m.get("type") == "session"] if b.ready() else []
        b.close()
        if not left:
            return True
        if time.monotonic() > end:
            return False
        time.sleep(2)


def worker(on_change, stopping):
    while not stopping.is_set():
        try:
            if util.is_mounted() and repo.exists():
                run_once(on_change)
                maybe_resize()
        except Exception as e:  # noqa: BLE001 - weiterlaufen
            util.log.warning(f"Puffer-Übertragung: {e}")
        _wake.wait(INTERVAL)
        _wake.clear()
