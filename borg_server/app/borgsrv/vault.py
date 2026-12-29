# SPDX-License-Identifier: GPL-3.0-or-later
"""Tresor: alle Geheimnisse der App verschlüsselt in einer KeePass-Datei.

``/data/keys.kdbx`` ist eine echte KeePass-Datei (KDBX 4, AES-256, Argon2id).
Sie lässt sich mit KeePassXC oder KeePassDX und der Schlüsseldatei öffnen: je
Bereich eine Gruppe, je Geheimnis ein Eintrag mit dem Inhalt als Anhang. Mit der
Identität wandert nur diese verschlüsselte Datei auf die Platte.

Der Hauptschlüssel ist eine KeePass-Schlüsseldatei (XML, Version 2.0) mit 256
Zufallsbits in ``/data/vault/master.keyx``. ``backup_exclude`` in config.yaml
hält ihn aus den Backups von Home Assistant heraus. Nach einer Wiederherstellung
aus einem HA-Backup oder an einem neuen Host fragt die Oberfläche deshalb nach dem
Hauptschlüssel; man sieht ihn dort auch, wenn man sich bewusst dafür entscheidet.

Entschlüsselt liegen die Geheimnisse nur im Arbeitsspeicher der App. Was ein
anderes Programm als Datei braucht (Host-Keys für sshd, Schlüssel von Syncthing),
landet in ``SECRETS_DIR`` (tmpfs unter /dev/shm), nie in /data.
"""

import hashlib
import io
import json
import os
import re
import secrets
import shutil
import tempfile
import threading

from . import util
from .i18n import tr, tr_later

DB_FILE = os.path.join(util.DATA_DIR, "keys.kdbx")
KEY_DIR = os.path.join(util.DATA_DIR, "vault")
KEY_FILE = os.path.join(KEY_DIR, "master.keyx")
SECRETS_DIR = os.environ.get("SECRETS_DIR", "/dev/shm/borgsrv")
KDF_MEMORY = int(os.environ.get("VAULT_KDF_MEMORY", str(64 * 1024 * 1024)))
KDF_ITERATIONS = int(os.environ.get("VAULT_KDF_ITERATIONS", "10"))
KDF_PARALLELISM = 2
KEY_BYTES = 32
PATH_FIELD = "borg-server-pfad"
ROOT_GROUP = "Borg Server"
ENTRIES = {
    "ssh/ssh_host_ed25519_key": ("SSH", tr_later("Host-Key ed25519")),
    "ssh/ssh_host_rsa_key": ("SSH", tr_later("Host-Key RSA")),
    "ha_agent_token": ("Home Assistant", tr_later("Token des Backup-Speicherorts")),
    "ha_backup_keys.json": ("Home Assistant", tr_later("Backup-Schlüssel der HA-Clients")),
    "mqtt_passwords.json": ("MQTT", tr_later("Passwörter der Broker")),
    "shelly_backup_keys.json": ("Shelly", tr_later("Einmalschlüssel laufender Sicherungen")),
    "syncthing/key.pem": ("Syncthing", tr_later("Geräteschlüssel")),
    "whatsapp_keys.json": ("WhatsApp", tr_later("Backup-Schlüssel der Geräte")),
    "signal_keys.json": ("Signal", tr_later("Wiederherstellungsschlüssel der Geräte")),
    "threema_keys.json": ("Threema", tr_later("Passwörter der Daten-Backups")),
    "fritzbox_passwords.json": ("Fritzbox", tr_later("Kennwörter der Sicherungsdateien")),
}
LEGACY_FILES = ("ssh/ssh_host_ed25519_key", "ssh/ssh_host_rsa_key", "ha_agent_token", "ha_backup_keys.json",
                "syncthing/key.pem")
HEX_RE = re.compile(r"^[0-9A-Fa-f]{64}$")

OPEN = "open"
LOCKED = "locked"
WRONG_KEY = "wrong_key"

_lock = threading.RLock()
_opened = threading.Event()
_state = {"status": LOCKED, "secrets": None, "db": None, "on_change": None}


class Locked(RuntimeError):
    """Der Tresor ist zu: der Hauptschlüssel fehlt oder passt nicht."""


class InvalidKey(ValueError):
    """Eingegebener Hauptschlüssel ist unbrauchbar; die Meldung ist für den Nutzer gedacht."""


def _keepass():
    import pykeepass
    from pykeepass.kdbx_parsing import kdf_uuids
    return pykeepass, kdf_uuids


def key_file_text(key):
    """Schlüsseldatei im Format von KeePass (XML 2.0) für 32 Schlüsselbytes."""
    digest = hashlib.sha256(key).hexdigest()[:8].upper()
    hex_key = key.hex().upper()
    groups = " ".join(hex_key[i:i + 8] for i in range(0, len(hex_key), 8))
    return ('<?xml version="1.0" encoding="utf-8"?>\n<KeyFile>\n\t<Meta>\n\t\t<Version>2.0</Version>\n\t</Meta>\n'
            f'\t<Key>\n\t\t<Data Hash="{digest}">{groups}</Data>\n\t</Key>\n</KeyFile>\n')


def parse_key(text):
    """Hauptschlüssel aus Eingabe oder Schlüsseldatei lesen (64 Hex-Zeichen, Leerzeichen egal)."""
    text = (text or "").strip()
    if "<KeyFile" in text:
        match = re.search(r"<Data(?:\s+Hash=\"([0-9A-Fa-f]{8})\")?\s*>([^<]*)</Data>", text)
        if not match:
            raise InvalidKey(tr("Die Schlüsseldatei enthält keinen Schlüssel."))
        hex_key = re.sub(r"\s+", "", match.group(2))
        if not HEX_RE.match(hex_key):
            raise InvalidKey(tr("Die Schlüsseldatei hat ein unbekanntes Format."))
        key = bytes.fromhex(hex_key)
        if match.group(1) and hashlib.sha256(key).hexdigest()[:8].upper() != match.group(1).upper():
            raise InvalidKey(tr("Die Schlüsseldatei ist beschädigt (Prüfsumme passt nicht)."))
        return key
    hex_key = re.sub(r"[\s-]+", "", text)
    if not HEX_RE.match(hex_key):
        raise InvalidKey(tr("Der Hauptschlüssel besteht aus 64 Zeichen 0–9 und A–F (Leerzeichen sind egal)."))
    return bytes.fromhex(hex_key)


def _read_key():
    try:
        with open(KEY_FILE, encoding="utf-8") as f:
            return parse_key(f.read())
    except FileNotFoundError:
        return None
    except InvalidKey:
        return None


def _write_private(path, data, mode=0o600):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _write_key(key):
    _write_private(KEY_FILE, key_file_text(key).encode())
    os.chmod(KEY_DIR, 0o700)


def _key_stream(key):
    return io.BytesIO(key_file_text(key).encode())


def _load(key):
    pykeepass, _ = _keepass()
    try:
        db = pykeepass.PyKeePass(DB_FILE, keyfile=_key_stream(key))
    except Exception as e:
        raise InvalidKey(tr("Der Hauptschlüssel passt nicht zu keys.kdbx.")) from e
    found = {}
    for entry in db.entries:
        rel = entry.get_custom_property(PATH_FIELD)
        if rel in ENTRIES and entry.attachments:
            found[rel] = entry.attachments[0].data
    return db, found


def _new_db(key):
    pykeepass, kdf_uuids = _keepass()
    fd, tmp = tempfile.mkstemp(dir=util.DATA_DIR, prefix=".tmp-keys-")
    os.close(fd)
    try:
        db = pykeepass.create_database(tmp, keyfile=_key_stream(key))
    finally:
        os.unlink(tmp)
    params = db.kdbx.header.value.dynamic_header.kdf_parameters.data.dict
    params["$UUID"].value = kdf_uuids["argon2id"]
    params["M"].value = KDF_MEMORY
    params["I"].value = KDF_ITERATIONS
    params["P"].value = KDF_PARALLELISM
    db.root_group.name = ROOT_GROUP
    return db


def _fill(db, found):
    for entry in list(db.entries):
        db.delete_entry(entry)
    for group in list(db.root_group.subgroups):
        db.delete_group(group)
    while db.binaries:
        db.delete_binary(0)
    groups = {}
    for rel in sorted(found):
        group_name, title = ENTRIES[rel]
        if group_name not in groups:
            groups[group_name] = db.add_group(db.root_group, group_name)
        entry = db.add_entry(groups[group_name], title, "", "")
        entry.set_custom_property(PATH_FIELD, rel)
        entry.add_attachment(db.add_binary(found[rel], protected=True), os.path.basename(rel))


def _save_db(db, found):
    _fill(db, found)
    fd, tmp = tempfile.mkstemp(dir=util.DATA_DIR, prefix=".tmp-keys-")
    os.close(fd)
    try:
        db.save(tmp)
        with open(tmp, "rb") as f:
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, DB_FILE)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _legacy_secrets():
    found = {}
    for rel in LEGACY_FILES:
        path = os.path.join(util.DATA_DIR, rel)
        if os.path.isfile(path) and not os.path.islink(path):
            with open(path, "rb") as f:
                found[rel] = f.read()
    return found


def _drop_legacy(rels):
    for rel in rels:
        path = os.path.join(util.DATA_DIR, rel)
        if os.path.isfile(path) and not os.path.islink(path):
            os.unlink(path)


def _become_open(db, found):
    legacy = _legacy_secrets()
    if legacy:
        found = {**found, **legacy}
        _save_db(db, found)
        _drop_legacy(legacy)
        util.log.info(f"Tresor: {len(legacy)} Geheimnis(se) aus Klartext-Dateien übernommen und die Dateien gelöscht.")
    _state.update(status=OPEN, secrets=found, db=db)
    _materialize_all()
    _opened.set()
    if legacy:
        _notify()


def prepare():
    """Beim Start: Tresor öffnen, anlegen oder alte Klartext-Geheimnisse übernehmen. Ergebnis: Status."""
    with _lock:
        key = _read_key()
        if not os.path.exists(DB_FILE):
            key = key or secrets.token_bytes(KEY_BYTES)
            _write_key(key)
            db = _new_db(key)
            _save_db(db, {})
            util.log.info("Tresor keys.kdbx angelegt.")
            _become_open(db, {})
            _notify()
            return OPEN
        if key is None:
            return _lock_up(LOCKED, tr("Tresor ist zu: Hauptschlüssel fehlt (neuer Host oder Wiederherstellung "
                                    "aus einem HA-Backup). Bitte in der Oberfläche eingeben."))
        try:
            db, found = _load(key)
        except InvalidKey:
            return _lock_up(WRONG_KEY, tr("Tresor ist zu: Der Hauptschlüssel passt nicht zu keys.kdbx. "
                                       "Bitte in der Oberfläche den richtigen eingeben."))
        _become_open(db, found)
        return OPEN


def _lock_up(status, message):
    _state.update(status=status, secrets=None, db=None)
    _opened.clear()
    util.log.warning(message)
    return status


def reload():
    """keys.kdbx neu lesen (nach Übernahme von der Platte). Ergebnis: Status."""
    with _lock:
        _state.update(status=LOCKED, secrets=None, db=None)
        _opened.clear()
        return prepare()


def unlock(text):
    """Hauptschlüssel aus der Oberfläche: prüfen, ablegen und den Tresor öffnen."""
    key = parse_key(text)
    with _lock:
        if is_open():
            raise InvalidKey(tr("Der Tresor ist schon offen."))
        if not os.path.exists(DB_FILE):
            raise InvalidKey(tr("Es gibt keine keys.kdbx."))
        db, found = _load(key)
        _write_key(key)
        util.log.info("Tresor mit dem eingegebenen Hauptschlüssel geöffnet.")
        _become_open(db, found)
    _notify()


def start_over():
    """Neuen, leeren Tresor mit neuem Hauptschlüssel anlegen; alle bisherigen Geheimnisse sind verloren."""
    with _lock:
        if is_open():
            raise InvalidKey(tr("Der Tresor ist offen; neu anfangen geht nur, solange der Hauptschlüssel fehlt."))
        old = DB_FILE + ".alt"
        if os.path.exists(DB_FILE):
            os.replace(DB_FILE, old)
        key = secrets.token_bytes(KEY_BYTES)
        _write_key(key)
        db = _new_db(key)
        _save_db(db, {})
        util.log.warning("Tresor neu angelegt: Host-Keys, Token und Schlüssel werden neu erzeugt "
                         "(die alte Datei liegt als keys.kdbx.alt in /data).")
        _become_open(db, {})
    _notify()


def wait_open(stopping, timeout=None):
    """Warten, bis der Tresor offen ist (oder ``stopping`` gesetzt). Ergebnis: offen?"""
    while not stopping.is_set():
        if _opened.wait(timeout or 1):
            return True
        if timeout:
            return False
    return False


def on_change(callback):
    """Rückruf nach jeder Änderung an keys.kdbx (zum Spiegeln auf die Platte)."""
    _state["on_change"] = callback


def _notify():
    callback = _state["on_change"]
    if callback:
        callback()


def is_open():
    """Ist der Tresor entschlüsselt?"""
    return _state["status"] == OPEN


def status():
    """Für die Oberfläche: Zustand und Inhalt (nur Namen, nie Geheimnisse)."""
    with _lock:
        found = _state["secrets"] or {}
        return {"status": _state["status"], "file": os.path.basename(DB_FILE),
                "entries": [tr(ENTRIES[rel][1]) for rel in sorted(found)], "runtime_dir": SECRETS_DIR}


def master_key():
    """Hauptschlüssel zum Aufschreiben: 64 Hex-Zeichen in Achtergruppen, dazu die Schlüsseldatei."""
    with _lock:
        if not is_open():
            raise Locked(tr("Der Tresor ist zu."))
        key = _read_key()
    hex_key = key.hex().upper()
    return {"key": " ".join(hex_key[i:i + 8] for i in range(0, len(hex_key), 8)), "file": key_file_text(key),
            "file_name": "borg-server-master.keyx"}


def read(rel):
    """Geheimnis als Bytes (None, wenn es keins gibt oder der Tresor zu ist)."""
    with _lock:
        return (_state["secrets"] or {}).get(rel)


def read_json(rel, default):
    """Geheimnis als JSON lesen; fehlt es oder ist der Tresor zu, ``default``."""
    data = read(rel)
    if data is None:
        return default
    try:
        return json.loads(data)
    except ValueError:
        return default


def write(rel, data):
    """Geheimnis setzen (``None`` löscht es) und keys.kdbx sofort neu schreiben."""
    if rel not in ENTRIES:
        raise ValueError(tr("Unbekanntes Geheimnis: {name}", name=rel))
    with _lock:
        if not is_open():
            raise Locked(tr("Der Tresor ist zu; Geheimnisse lassen sich erst nach Eingabe des Hauptschlüssels ändern."))
        found = dict(_state["secrets"])
        if data is None:
            if found.pop(rel, None) is None:
                return
        elif found.get(rel) == data:
            return
        else:
            found[rel] = data
        _save_db(_state["db"], found)
        _state["secrets"] = found
        _materialize(rel)
    _notify()


def write_json(rel, value):
    """Geheimnis als JSON speichern."""
    write(rel, json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True).encode())


def runtime_path(rel):
    """Pfad der entschlüsselten Datei im Arbeitsspeicher (für sshd und Syncthing)."""
    return os.path.join(SECRETS_DIR, rel)


def _materialize(rel):
    path = runtime_path(rel)
    data = _state["secrets"].get(rel)
    if data is None:
        if os.path.exists(path):
            os.unlink(path)
        return
    _write_private(path, data)


def _materialize_all():
    if os.path.isdir(SECRETS_DIR):
        shutil.rmtree(SECRETS_DIR)
    os.makedirs(SECRETS_DIR, exist_ok=True)
    os.chmod(SECRETS_DIR, 0o711)
    for rel in _state["secrets"]:
        _materialize(rel)


def hand_to(rel, user):
    """Entschlüsselte Datei einem anderen Benutzer geben (Syncthing läuft als borg)."""
    path = runtime_path(rel)
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    util.run(["chown", f"{user}:{user}", directory, *([path] if os.path.exists(path) else [])])
    return path
