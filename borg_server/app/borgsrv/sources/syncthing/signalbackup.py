# SPDX-License-Identifier: GPL-3.0-or-later
"""Signal-Backups auf dem Gerät (Ordner ``SignalBackups``, seit Signal 8.30) entschlüsseln und bitgleich zurückbauen.

Je Stand gibt es einen Ordner ``signal-backup-…`` mit ``metadata`` (verschlüsselte Backup-ID), ``files`` (Liste der
Medien) und ``main`` (IV, AES-256-CBC, HMAC-SHA256; darin mit gzip gepackte Chats). Die Medien liegen für alle Stände
gemeinsam in ``SignalBackups/files``, jede Datei mit einem eigenen Schlüssel, der in ``main`` steht. Format nach den
Protobuf-Dateien von Signal und https://github.com/marcschwaiger/signal-backup-v2-helper.

Entschlüsselt wird deshalb nur ``main``: Ins Archiv kommen ``main.gz`` und ``main.signal-kopf.json`` (IV, Prüfsumme
und Backup-ID des Originals). Mit demselben Schlüssel entsteht daraus wieder genau dieselbe Datei; das prüft ``decrypt`` vorher.
Alle anderen Dateien bleiben, wie sie sind, die Medien lassen sich mit ``main.gz`` öffnen.
"""

import hashlib
import hmac
import json
import os
import secrets

from cryptography.hazmat.primitives import hashes, padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ... import util
from ...i18n import tr
from .protowire import Message

SNAPSHOT_PREFIX = "signal-backup-"
MAIN = "main"
READABLE_SUFFIX = ".gz"
HEADER_SUFFIX = ".signal-kopf.json"
GZIP_MAGIC = b"\x1f\x8b"
IV_LENGTH = 16
NONCE_LENGTH = 12
MAC_LENGTH = 32
KEY_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyz"
CHUNK = 1024 * 1024
SKIPPED_DIRS = (".stfolder", ".stversions")


class SignalError(Exception):
    """Backup lässt sich nicht öffnen; die Meldung ist für den Nutzer gedacht."""


def _hkdf(secret, info, length):
    return HKDF(hashes.SHA256(), length, None, info).derive(secret)


def _backup_key(recovery_key):
    return _hkdf(recovery_key.encode(), b"20240801_SIGNAL_BACKUP_KEY", 32)


def _id_cipher(recovery_key, nonce):
    metadata_key = _hkdf(_backup_key(recovery_key), b"20241011_SIGNAL_LOCAL_BACKUP_METADATA_KEY", 32)
    return Cipher(algorithms.AES(metadata_key), modes.CTR(nonce + bytes(4))).encryptor()


def _backup_id(recovery_key, metadata):
    encrypted_id = Message(metadata).message(2)
    nonce = encrypted_id.bytes(1)
    if len(nonce) != NONCE_LENGTH or not encrypted_id.bytes(2):
        raise ValueError("backup id")
    return _id_cipher(recovery_key, nonce).update(encrypted_id.bytes(2))


def _message_keys(recovery_key, backup_id):
    info = b"20241007_SIGNAL_BACKUP_ENCRYPT_MESSAGE_BACKUP:" + backup_id
    keys = _hkdf(_backup_key(recovery_key), info, 64)
    return keys[32:], keys[:32]


def _metadata_for(recovery_key, metadata, backup_id):
    nonce = secrets.token_bytes(NONCE_LENGTH)
    encrypted_id = Message(metadata).message(2)
    for old, new in ((encrypted_id.bytes(1), nonce),
                     (encrypted_id.bytes(2), _id_cipher(recovery_key, nonce).update(backup_id))):
        if metadata.count(old) != 1:
            raise SignalError(tr("Unbekanntes Format des Signal-Backups."))
        metadata = metadata.replace(old, new)
    return metadata


def _chunks(f, length):
    while length > 0:
        data = f.read(min(CHUNK, length))
        if not data:
            raise SignalError(tr("Die Datei ist leer oder abgeschnitten."))
        length -= len(data)
        yield data


def _mac_matches(path, mac_key):
    length = os.path.getsize(path) - MAC_LENGTH
    mac = hmac.new(mac_key, digestmod=hashlib.sha256)
    with open(path, "rb") as f:
        for data in _chunks(f, length):
            mac.update(data)
        return length > IV_LENGTH and hmac.compare_digest(mac.digest(), f.read())


def open_encrypted(source, target, aes_key, mac_key, length=None):
    """Datei (IV, AES-CBC, HMAC) prüfen und entschlüsseln, höchstens ``length`` Bytes; False bei falscher Prüfsumme."""
    if not _mac_matches(source, mac_key):
        return False
    with open(source, "rb") as f, open(target, "wb") as out:
        cipher = Cipher(algorithms.AES(aes_key), modes.CBC(f.read(IV_LENGTH))).decryptor()
        unpad = padding.PKCS7(128).unpadder()
        for data in _chunks(f, os.path.getsize(source) - IV_LENGTH - MAC_LENGTH):
            out.write(unpad.update(cipher.update(data)))
        out.write(unpad.update(cipher.finalize()) + unpad.finalize())
        if length is not None and out.tell() > length:
            out.truncate(length)
    return True


def _encrypted_chunks(path, iv, aes_key, mac_key):
    cipher = Cipher(algorithms.AES(aes_key), modes.CBC(iv)).encryptor()
    pad = padding.PKCS7(128).padder()
    mac = hmac.new(mac_key, iv, hashlib.sha256)
    yield iv
    with open(path, "rb") as f:
        while data := f.read(CHUNK):
            block = cipher.update(pad.update(data))
            mac.update(block)
            yield block
    block = cipher.update(pad.finalize()) + cipher.finalize()
    mac.update(block)
    yield block
    yield mac.digest()


def _sha256(chunks):
    digest = hashlib.sha256()
    for data in chunks:
        digest.update(data)
    return digest.hexdigest()


def _file_sha256(path):
    with open(path, "rb") as f:
        return _sha256(iter(lambda: f.read(CHUNK), b""))


def _unlink(*paths):
    for path in paths:
        if os.path.exists(path):
            os.unlink(path)


def decrypt(snapshot, target, keys):
    """``main`` des Ordners ``snapshot`` nach ``target`` + ``.gz`` entschlüsseln, samt Kopfdatei daneben."""
    readable, header = target + READABLE_SUFFIX, target + HEADER_SUFFIX
    try:
        _decrypt(snapshot, readable, header, keys)
    except ValueError as e:
        _unlink(readable, header)
        raise SignalError(tr("Unbekanntes Format des Signal-Backups.")) from e
    except BaseException:
        _unlink(readable, header)
        raise


def _decrypt(snapshot, readable, header, keys):
    main = os.path.join(snapshot, MAIN)
    with open(os.path.join(snapshot, "metadata"), "rb") as f:
        metadata = f.read()
    for key in keys:
        backup_id = _backup_id(key, metadata)
        aes_key, mac_key = _message_keys(key, backup_id)
        if open_encrypted(main, readable, aes_key, mac_key):
            break
    else:
        raise SignalError(tr("Der hinterlegte Schlüssel passt nicht, oder die Datei ist beschädigt."))
    with open(readable, "rb") as f:
        if f.read(2) != GZIP_MAGIC:
            raise ValueError("gzip")
    with open(main, "rb") as f:
        iv = f.read(IV_LENGTH)
    original = _file_sha256(main)
    if _sha256(_encrypted_chunks(readable, iv, aes_key, mac_key)) != original:
        raise SignalError(tr("Wiederverschlüsseln ergibt nicht dieselbe Datei; sie bleibt verschlüsselt."))
    with open(header, "w", encoding="utf-8") as f:
        json.dump({"iv": iv.hex(), "sha256": original, "id": backup_id.hex()}, f)
    times = os.stat(main)
    for path in (readable, header):
        os.chmod(path, 0o600)
        os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns))


def rebuild(snapshot, keys):
    """Aus ``main.gz`` im Ordner ``snapshot`` wieder das ursprüngliche ``main`` bauen (bitgleich, sonst SignalError)."""
    main = os.path.join(snapshot, MAIN)
    with open(main + HEADER_SUFFIX, encoding="utf-8") as f:
        info = json.load(f)
    for key in keys:
        _write_main(main, bytes.fromhex(info["iv"]), key, bytes.fromhex(info["id"]))
        if _file_sha256(main) == info["sha256"]:
            _unlink(main + READABLE_SUFFIX, main + HEADER_SUFFIX)
            return
    _unlink(main)
    raise SignalError(tr("Keiner der hinterlegten Schlüssel gehört zu diesem Signal-Backup."))


def _write_main(main, iv, key, backup_id):
    with open(main, "wb") as out:
        for data in _encrypted_chunks(main + READABLE_SUFFIX, iv, *_message_keys(key, backup_id)):
            out.write(data)


def change_key(snapshot, key):
    """Stand ``snapshot`` mit einem anderen Wiederherstellungsschlüssel verschlüsseln (``main`` und ``metadata``)."""
    main, metadata_file = os.path.join(snapshot, MAIN), os.path.join(snapshot, "metadata")
    with open(main + HEADER_SUFFIX, encoding="utf-8") as f:
        backup_id = bytes.fromhex(json.load(f)["id"])
    with open(metadata_file, "rb") as f:
        metadata = _metadata_for(key, f.read(), backup_id)
    _write_main(main, secrets.token_bytes(IV_LENGTH), key, backup_id)
    with open(metadata_file, "wb") as f:
        f.write(metadata)
    _unlink(main + READABLE_SUFFIX, main + HEADER_SUFFIX)


def new_key():
    """Zufälliger Schlüssel in der Form des Wiederherstellungsschlüssels von Signal (64 Zeichen 0–9, a–z)."""
    return "".join(secrets.choice(KEY_ALPHABET) for _ in range(64))


def decrypted_snapshots(root):
    """Ordner unter ``root`` mit entschlüsselt abgelegtem Stand, der neueste zuletzt."""
    return sorted((d for d, _, names in os.walk(root) if MAIN + HEADER_SUFFIX in names and MAIN + READABLE_SUFFIX in names),
                  key=os.path.basename)


def encrypt_tree(root, convert):
    """Alle Stände unter ``root`` mit ``convert(ordner)`` wieder verschlüsseln; liefert ihre Anzahl."""
    found = decrypted_snapshots(root)
    for snapshot in found:
        convert(snapshot)
    return len(found)


def _snapshots(base, dirs):
    found = []
    for top in dirs:
        for directory, subdirs, names in os.walk(os.path.join(base, top)):
            subdirs[:] = [d for d in subdirs if d not in SKIPPED_DIRS]
            if os.path.basename(directory).startswith(SNAPSHOT_PREFIX) and {MAIN, "metadata"} <= set(names):
                found.append(os.path.relpath(directory, base))
    return sorted(found)


def decrypt_inbox(client_name, base, dirs, staging, keys):
    """Signal-Stände des Eingangs nach ``staging`` entschlüsseln; der Eingang bleibt, wie er ist.

    Ergebnis: (entschlüsselte Dateien relativ zu ``staging``, ersetzte Dateien relativ zu ``base``, Hinweise).
    """
    decrypted, replaced, notes = [], [], []
    for rel in _snapshots(base, dirs):
        main = os.path.join(rel, MAIN)
        try:
            os.makedirs(os.path.join(staging, rel), exist_ok=True)
            decrypt(os.path.join(base, rel), os.path.join(staging, main), keys)
        except (SignalError, OSError) as e:
            util.log.warning(f"[{client_name}] {rel} bleibt verschlüsselt: {e}")
            notes.append(f"{os.path.basename(rel)}: {e}")
            continue
        decrypted += [main + READABLE_SUFFIX, main + HEADER_SUFFIX]
        replaced.append(main)
    if replaced:
        util.log.info(f"[{client_name}] {len(replaced)} Signal-Stand/Stände für das Archiv entschlüsselt.")
    return decrypted, replaced, notes
