# SPDX-License-Identifier: GPL-3.0-or-later
"""Identität der App auf der Platte spiegeln, damit die Platte selbsttragend ist.

Zur Identität gehören die öffentlichen SSH-Host-Keys, die Clients, die
Einstellungen, das Zertifikat von Syncthing (die Geräte-ID) und der Tresor
``keys.kdbx`` mit allen Geheimnissen (siehe vault.py). Sie liegen in /data und
zusätzlich auf der Platte unter ``.borgsrv/identity``; Geheimnisse dort nur
verschlüsselt. Der Hauptschlüssel des Tresors kommt nie auf die Platte. Steckt die Platte an einem
anderen Host (neue Installation der App), übernimmt die App beim Start alles von
der Platte: die Clients behalten Host-Key, Zugang und Einstellungen, nur die
Adresse ändert sich.

Abgleich beim Einhängen (``sync``) über Prüfsummen. In /data steht, welcher Stand
zuletzt auf der Platte lag (``state/identity.json``):

* Platte ohne Identität           -> /data auf die Platte schreiben
* beide gleich                    -> nichts tun
* /data frisch (nie abgeglichen, keine Clients, keine Einstellungen) -> von der Platte übernehmen
* Platte unverändert seit dem letzten Abgleich -> Platte aktualisieren
* /data unverändert, Platte neuer (war an einem anderen Host) -> übernehmen
* beide geändert                  -> Konflikt; die Oberfläche fragt, nichts wird überschrieben

Bis 0.5.12 lagen die Geheimnisse im Klartext in der Identität (``LEGACY_SECRETS``).
Eine solche Platte gilt mit der alten Prüfsumme als unverändert; beim Übernehmen
kommen die Klartext-Dateien mit, der Tresor übernimmt sie danach. Sobald
keys.kdbx auf der Platte liegt, verschwinden die Klartext-Dateien dort.
"""

import hashlib
import json
import os
import shutil
import threading

from . import util, vault

FILES = (
    "ssh/ssh_host_ed25519_key.pub",
    "ssh/ssh_host_rsa_key.pub",
    "clients.json",
    "settings.json",
    "syncthing/cert.pem",
    "keys.kdbx",
)
SECRET = ("settings.json", "keys.kdbx")
LEGACY_SECRETS = vault.LEGACY_FILES
LEGACY_FILES = (
    "ssh/ssh_host_ed25519_key",
    "ssh/ssh_host_ed25519_key.pub",
    "ssh/ssh_host_rsa_key",
    "ssh/ssh_host_rsa_key.pub",
    "clients.json",
    "settings.json",
    "ha_agent_token",
    "ha_backup_keys.json",
    "syncthing/cert.pem",
    "syncthing/key.pem",
)
FRESH_MARKERS = ("clients.json", "settings.json")
META = "meta.json"
MISSING_FILE_MARK = b"-"
PRESENT_FILE_MARK = b"+"

_lock = threading.RLock()
_state = {"conflict": None, "last": None}


def disk_dir():
    """Ordner der Identität auf der Platte."""
    return os.path.join(util.MOUNT_POINT, ".borgsrv", "identity")


def _state_file():
    return os.path.join(util.STATE_DIR, "identity.json")


def _read_bytes(base, rel):
    try:
        with open(os.path.join(base, rel), "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def _checksum(base, files=FILES):
    checksum = hashlib.sha256()
    for rel in files:
        data = _read_bytes(base, rel)
        checksum.update(rel.encode() + b"\0")
        checksum.update(MISSING_FILE_MARK if data is None else PRESENT_FILE_MARK + hashlib.sha256(data).digest())
    return checksum.hexdigest()


def _client_names(base):
    try:
        return sorted(c.get("name", "?") for c in json.loads(_read_bytes(base, "clients.json") or b"[]"))
    except ValueError:
        return []


def _disk_meta(base):
    if base != disk_dir():
        return {}
    try:
        return json.loads(_read_bytes(base, META) or b"{}")
    except ValueError:
        return {}


def _summary_for_ui(base):
    clients = _client_names(base)
    pub = (_read_bytes(base, "ssh/ssh_host_ed25519_key.pub") or b"").decode(errors="replace").split()
    meta = _disk_meta(base)
    return {"clients": clients, "host_key": pub[1][-16:] if len(pub) > 1 else "",
            "saved_at": meta.get("saved_at"), "host": meta.get("host")}


def _is_legacy(base):
    return not os.path.exists(os.path.join(base, "keys.kdbx")) and any(
        os.path.isfile(os.path.join(base, rel)) for rel in LEGACY_SECRETS)


def _drop_legacy_secrets(base):
    for rel in LEGACY_SECRETS:
        path = os.path.join(base, rel)
        if os.path.isfile(path):
            os.unlink(path)


def _copy_identity_files(src_base, dst_base, files=FILES):
    os.makedirs(dst_base, mode=0o700, exist_ok=True)
    os.chmod(dst_base, 0o700)
    for rel in files:
        src, dst = os.path.join(src_base, rel), os.path.join(dst_base, rel)
        if not os.path.exists(src):
            if os.path.exists(dst):
                os.unlink(dst)
            continue
        os.makedirs(os.path.dirname(dst), mode=0o700, exist_ok=True)
        tmp = dst + ".tmp"
        shutil.copyfile(src, tmp)
        os.chmod(tmp, 0o600 if rel in SECRET or rel in LEGACY_SECRETS else 0o644)
        with open(tmp, "rb") as f:
            os.fsync(f.fileno())
        os.replace(tmp, dst)


def _remember_synced(checksum):
    util.write_json(_state_file(), {"synced": checksum})


def _last_synced():
    return util.read_json(_state_file(), {}).get("synced")


def has_disk_copy():
    """Liegt auf der Platte schon eine Identität?"""
    return os.path.exists(os.path.join(disk_dir(), META))


def _is_fresh_install():
    never_synced = _last_synced() is None
    return never_synced and not any(os.path.exists(os.path.join(util.DATA_DIR, f)) for f in FRESH_MARKERS)


def save(force=False):
    """/data auf die Platte schreiben. Nicht bei offenem Konflikt (außer ausdrücklich)."""
    with _lock:
        if not util.is_mounted():
            return False
        if _state["conflict"] and not force:
            return False
        d = disk_dir()
        _copy_identity_files(util.DATA_DIR, d)
        if os.path.exists(os.path.join(d, "keys.kdbx")):
            _drop_legacy_secrets(d)
        util.write_json(os.path.join(d, META), {
            "saved_at": util.iso(util.now()), "app_version": os.environ.get("APP_VERSION", "dev"),
            "host": os.environ.get("HOSTNAME", ""),
        })
        os.chmod(os.path.join(d, META), 0o600)
        _remember_synced(_checksum(util.DATA_DIR))
        _state["conflict"] = None
        return True


def restore():
    """Identität von der Platte nach /data übernehmen (eine alte Platte samt Klartext-Geheimnissen)."""
    with _lock:
        legacy = _is_legacy(disk_dir())
        _copy_identity_files(disk_dir(), util.DATA_DIR, LEGACY_FILES if legacy else FILES)
        if legacy and os.path.exists(os.path.join(util.DATA_DIR, "keys.kdbx")):
            os.unlink(os.path.join(util.DATA_DIR, "keys.kdbx"))
        _remember_synced(_checksum(util.DATA_DIR))
        _state["conflict"] = None


def sync():
    """Nach dem Einhängen abgleichen. Ergebnis: saved, same, restored, conflict oder None (keine Platte)."""
    with _lock:
        if not util.is_mounted():
            return None
        result = _reconcile()
        _state["last"] = result
        if result == "restored":
            util.log.info("Identität von der Platte übernommen (Host-Keys, Clients, Einstellungen, Token).")
        elif result == "conflict":
            util.log.warning("Identität: Platte und App-Daten wurden beide geändert. Bitte in der Oberfläche "
                             "entscheiden (Einstellungen → Identität auf der Platte).")
        return result


def _reconcile():
    if not has_disk_copy():
        save(force=True)
        return "saved"
    mine, disk, last = _checksum(util.DATA_DIR), _checksum(disk_dir()), _last_synced()
    if mine == disk:
        _remember_synced(mine)
        _state["conflict"] = None
        return "same"
    if _is_fresh_install() or mine == last:
        restore()
        return "restored"
    if disk == last or (_is_legacy(disk_dir()) and _checksum(disk_dir(), LEGACY_FILES) == last):
        save(force=True)
        return "saved"
    _state["conflict"] = {"data": _summary_for_ui(util.DATA_DIR), "disk": _summary_for_ui(disk_dir())}
    return "conflict"


def status():
    """Zustand für die Oberfläche: Kopie auf der Platte, offener Konflikt, letztes Ergebnis."""
    with _lock:
        return {"on_disk": util.is_mounted() and has_disk_copy(), "conflict": _state["conflict"],
                "last": _state["last"]}
