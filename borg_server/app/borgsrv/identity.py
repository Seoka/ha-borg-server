# SPDX-License-Identifier: GPL-3.0-or-later
"""Identität der App auf der Platte spiegeln, damit die Platte selbsttragend ist.

Zur Identität gehören die SSH-Host-Keys, die Clients, die Einstellungen und das
Token des HA-Speicherorts. Sie liegen in /data und zusätzlich auf der Platte unter
``.borgsrv/identity``. Steckt die Platte an einem anderen Host (neue Installation
der App), übernimmt die App beim Start alles von der Platte: die Clients behalten
Host-Key, Zugang und Einstellungen, nur die Adresse ändert sich.

Abgleich beim Einhängen (``sync``) über Prüfsummen. In /data steht, welcher Stand
zuletzt auf der Platte lag (``state/identity.json``):

* Platte ohne Identität           -> /data auf die Platte schreiben
* beide gleich                    -> nichts tun
* /data frisch (keine Clients, keine Einstellungen) -> von der Platte übernehmen
* Platte unverändert seit dem letzten Abgleich -> Platte aktualisieren
* /data unverändert, Platte neuer (war an einem anderen Host) -> übernehmen
* beide geändert                  -> Konflikt; die Oberfläche fragt, nichts wird überschrieben
"""

import hashlib
import json
import os
import shutil
import threading

from . import util

FILES = (
    "ssh/ssh_host_ed25519_key",
    "ssh/ssh_host_ed25519_key.pub",
    "ssh/ssh_host_rsa_key",
    "ssh/ssh_host_rsa_key.pub",
    "clients.json",
    "settings.json",
    "ha_agent_token",
)
SECRET = ("ssh/ssh_host_ed25519_key", "ssh/ssh_host_rsa_key", "ha_agent_token", "settings.json")
FRESH_MARKERS = ("clients.json", "settings.json")
META = "meta.json"

_lock = threading.RLock()
_state = {"conflict": None, "last": None}


def disk_dir():
    return os.path.join(util.MOUNT_POINT, ".borgsrv", "identity")


def _state_file():
    return os.path.join(util.STATE_DIR, "identity.json")


def _read(base, rel):
    try:
        with open(os.path.join(base, rel), "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def _digest(base):
    """Prüfsumme über alle Identitätsdateien (fehlende zählen mit)."""
    h = hashlib.sha256()
    for rel in FILES:
        data = _read(base, rel)
        h.update(rel.encode() + b"\0")
        h.update(b"-" if data is None else b"+" + hashlib.sha256(data).digest())
    return h.hexdigest()


def _summary(base):
    """Kurzbeschreibung für die Oberfläche: Clients und Host-Key."""
    try:
        clients = sorted(c.get("name", "?") for c in json.loads(_read(base, "clients.json") or b"[]"))
    except ValueError:
        clients = []
    pub = (_read(base, "ssh/ssh_host_ed25519_key.pub") or b"").decode(errors="replace").split()
    meta = {}
    if base == disk_dir():
        try:
            meta = json.loads(_read(base, META) or b"{}")
        except ValueError:
            meta = {}
    return {"clients": clients, "host_key": pub[1][-16:] if len(pub) > 1 else "",
            "saved_at": meta.get("saved_at"), "host": meta.get("host")}


def _copy(src_base, dst_base):
    """Alle Identitätsdateien atomar kopieren; im Ziel fehlende Quelle -> Datei entfernen."""
    os.makedirs(os.path.join(dst_base, "ssh"), mode=0o700, exist_ok=True)
    os.chmod(dst_base, 0o700)
    for rel in FILES:
        src, dst = os.path.join(src_base, rel), os.path.join(dst_base, rel)
        if not os.path.exists(src):
            if os.path.exists(dst):
                os.unlink(dst)
            continue
        tmp = dst + ".tmp"
        shutil.copyfile(src, tmp)
        os.chmod(tmp, 0o600 if rel in SECRET else 0o644)
        with open(tmp, "rb") as f:
            os.fsync(f.fileno())
        os.replace(tmp, dst)


def _remember(digest):
    util.write_json(_state_file(), {"synced": digest})


def _synced():
    return util.read_json(_state_file(), {}).get("synced")


def has_disk_copy():
    return os.path.exists(os.path.join(disk_dir(), META))


def _fresh():
    return not any(os.path.exists(os.path.join(util.DATA_DIR, f)) for f in FRESH_MARKERS)


def save(force=False):
    """/data auf die Platte schreiben. Nicht bei offenem Konflikt (außer ausdrücklich)."""
    with _lock:
        if not util.is_mounted():
            return False
        if _state["conflict"] and not force:
            return False
        d = disk_dir()
        _copy(util.DATA_DIR, d)
        util.write_json(os.path.join(d, META), {
            "saved_at": util.iso(util.now()), "app_version": os.environ.get("APP_VERSION", "dev"),
            "host": os.environ.get("HOSTNAME", ""),
        })
        os.chmod(os.path.join(d, META), 0o600)
        _remember(_digest(util.DATA_DIR))
        _state["conflict"] = None
        return True


def restore():
    """Identität von der Platte nach /data übernehmen."""
    with _lock:
        _copy(disk_dir(), util.DATA_DIR)
        _remember(_digest(util.DATA_DIR))
        _state["conflict"] = None


def sync():
    """Nach dem Einhängen abgleichen. Ergebnis: saved, same, restored, conflict oder None (keine Platte)."""
    with _lock:
        if not util.is_mounted():
            return None
        if not has_disk_copy():
            save(force=True)
            result = "saved"
        else:
            mine, disk, last = _digest(util.DATA_DIR), _digest(disk_dir()), _synced()
            if mine == disk:
                _remember(mine)
                _state["conflict"] = None
                result = "same"
            elif _fresh() or mine == last:
                restore()
                result = "restored"
            elif disk == last:
                save(force=True)
                result = "saved"
            else:
                _state["conflict"] = {"data": _summary(util.DATA_DIR), "disk": _summary(disk_dir())}
                result = "conflict"
        _state["last"] = result
        if result == "restored":
            util.log.info("Identität von der Platte übernommen (Host-Keys, Clients, Einstellungen, Token).")
        elif result == "conflict":
            util.log.warning("Identität: Platte und App-Daten wurden beide geändert. Bitte in der Oberfläche "
                             "entscheiden (Einstellungen → Identität auf der Platte).")
        return result


def status():
    with _lock:
        return {"on_disk": util.is_mounted() and has_disk_copy(), "conflict": _state["conflict"],
                "last": _state["last"]}
