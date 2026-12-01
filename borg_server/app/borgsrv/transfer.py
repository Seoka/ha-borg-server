"""Puffer der App: anlegen, Belegung anzeigen und gepufferte Client-Stände ins Repo übertragen.

Die Übertragung läuft je Client, sobald keine Sitzung dieses Clients mehr
schreibt (Client-Sperre frei) und das Repo frei ist (``repo.write_lock`` und
die Borg-Sperre); die eigentliche Arbeit macht ``borgsrv.merge`` als borg.
"""

import json
import os
import threading

from . import buffer, repo, util

SIZE = int(os.environ.get("BUFFER_SIZE") or buffer.DEFAULT_SIZE)
EXTENT = int(os.environ.get("BUFFER_EXTENT") or buffer.DEFAULT_EXTENT)
INTERVAL = 10

_state = {"client": None, "since": None}
_wake = threading.Event()
_last_error = {}


MIN_EXTENTS = 4
SHARE = 5           # höchstens ein Fünftel des freien Platzes


def get():
    """Puffer in der angelegten Größe (sonst der gewünschten)."""
    t = util.read_json(os.path.join(repo.WORK, "puffer", "table.json"), None)
    if t and t.get("size") and t.get("extent") and os.path.exists(os.path.join(repo.WORK, "puffer.bin")):
        return buffer.Buffer(repo.WORK, t["size"], t["extent"])
    return buffer.Buffer(repo.WORK, SIZE, EXTENT)


def config():
    return get().config()


def _wanted_size(current):
    """Gewünschte Größe, aber nie mehr als ein Fünftel des freien Platzes (kleine Platten)."""
    st = os.statvfs(util.MOUNT_POINT)
    free = st.f_bavail * st.f_frsize + current
    size = min(SIZE, free // SHARE)
    return size - size % EXTENT


def prepare():
    """Puffer anlegen (einmalig am Stück) und Reste eines Neustarts aufräumen."""
    cur = get()
    have = os.path.getsize(cur.path) if os.path.exists(cur.path) else 0
    size = _wanted_size(have)
    if size < MIN_EXTENTS * EXTENT:
        util.log.warning(f"Kein Platz für den Puffer ({size / 2**20:.0f} MiB); Clients schreiben direkt ins Repo.")
        return
    b = buffer.Buffer(repo.WORK, size, EXTENT)
    if have and (have != size or cur.extent != EXTENT) and buffer.committed_units(cur) + \
            [m for m in cur.units() if m.get("type") == "blob"]:
        b = cur         # Größe ändert sich erst, wenn der Puffer leer ist
    try:
        created = b.ensure()
    except (OSError, buffer.BufferError_) as e:
        util.log.warning(f"Puffer: {e}")
        try:
            os.unlink(b.path + ".new")
        except OSError:
            pass
        return
    if created:
        util.log.info(f"Puffer angelegt: {b.size / 2**30:.1f} GiB am Stück ({b.path}).")
    for m in b.units():
        if m.get("type") == "blob" and m.get("state") != "complete":
            util.log.info(f"Puffer: unvollständiges HA-Backup {m.get('backup_id')} verworfen.")
            b.remove_unit(m["uid"])
    b.close()


def status():
    """Belegung und je Client, was noch nicht im Repo ist."""
    b = get()
    if not b.ready():
        return {"size": SIZE, "used": 0, "clients": {}, "transferring": None}
    u = b.usage()
    pend = buffer.pending_summary(b)
    pend.pop("_extents", None)
    return {"size": u["size"], "used": u["used"], "clients": pend, "transferring": dict(_state)["client"],
            "errors": dict(_last_error)}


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
        except Exception as e:  # noqa: BLE001 - weiterlaufen
            util.log.warning(f"Puffer-Übertragung: {e}")
        _wake.wait(INTERVAL)
        _wake.clear()
