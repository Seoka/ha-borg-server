# SPDX-License-Identifier: GPL-3.0-or-later
"""Daten-Backups von Threema (``threema-backup_….zip``) entschlüsseln und bitgleich zurückbauen.

Das Daten-Backup ist eine Zip-Datei, in der jede Datei mit dem Backup-Passwort verschlüsselt ist (AES-256). Ins Archiv
kommt dieselbe Zip-Datei ohne Verschlüsselung (``….lesbar.zip``) und ``….threema-kopf.json`` mit allem, was zum Zurückbauen
fehlt; dass dabei genau dieselbe Datei entsteht, prüft ``decrypt`` vorher.

Die Datei ``identity`` (Threema-ID mit geheimem Schlüssel) ist darin noch einmal mit demselben Passwort verschlüsselt
und bleibt es: Wer sie lesen kann, kann sich als diese Person ausgeben. Aufbau nach
https://github.com/threema-ch/threema-android (``BackupService``, ``RestoreService``).
"""

import base64
import hashlib
import json
import os
import re
import secrets
import zipfile
import zlib

from ... import util
from ...i18n import tr
from . import aeszip, threemaid

BACKUP_NAME = re.compile(r"threema-backup.*\.zip", re.IGNORECASE)
READABLE_SUFFIX = ".lesbar.zip"
HEADER_SUFFIX = ".threema-kopf.json"
IDENTITY = "identity"
CHUNK = 1024 * 1024
SKIPPED_DIRS = (".stfolder", ".stversions")
PASSWORD_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"


class ThreemaError(Exception):
    """Backup lässt sich nicht öffnen; die Meldung ist für den Nutzer gedacht."""


def _unlink(*paths):
    for path in paths:
        if os.path.exists(path):
            os.unlink(path)


def _file_sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _consume(chunks):
    return b"".join(chunks)


def _identity(readable, passwords):
    with zipfile.ZipFile(readable) as z:
        if IDENTITY not in z.namelist():
            return None
        text = z.read(IDENTITY).decode("ascii", "replace")
    for password in passwords:
        try:
            return threemaid.decrypt(text, password)
        except ValueError:
            continue
    raise ThreemaError(tr("Die Threema-ID im Backup lässt sich mit keinem hinterlegten Passwort öffnen."))


def decrypt(source, target, passwords):
    """Backup ``source`` nach ``target`` + ``.lesbar.zip`` entschlüsseln, samt Kopfdatei daneben."""
    readable, header = target + READABLE_SUFFIX, target + HEADER_SUFFIX
    try:
        _decrypt(source, readable, header, passwords)
    except aeszip.WrongPassword as e:
        _unlink(readable, header)
        raise ThreemaError(tr("Das hinterlegte Passwort passt nicht, oder die Datei ist beschädigt.")) from e
    except (ValueError, KeyError, zipfile.BadZipFile, zlib.error, NotImplementedError) as e:
        _unlink(readable, header)
        raise ThreemaError(tr("Unbekanntes Format des Threema-Backups.")) from e
    except BaseException:
        _unlink(readable, header)
        raise


def _fitting_password(f, entries, passwords):
    smallest = min(entries, key=lambda e: e.length)
    for password in passwords:
        try:
            _consume(aeszip.decrypted(f, smallest, password))
            return password
        except aeszip.WrongPassword:
            continue
    raise aeszip.WrongPassword("password")


def _decrypt(source, readable, header, passwords):
    pieces, position = [], 0
    with zipfile.ZipFile(source) as z, open(source, "rb") as f, open(readable, "wb") as out:
        entries = aeszip.entries(z, f)
        if not entries or not all(e.strength for e in entries):
            raise ValueError("not encrypted")
        password = _fitting_password(f, entries, passwords)
        writer = aeszip.Writer(out)
        for e in entries:
            begin = e.start - aeszip.CHECK_LENGTH - e.salt_length
            f.seek(position)
            pieces.append({"head": base64.b64encode(f.read(begin - position)).decode(), "strength": e.strength,
                           "salt": aeszip.salt(f, e).hex()})
            position = e.start + e.length + aeszip.MAC_LENGTH
            data = aeszip.checked(aeszip.decrypted(f, e, password), e.method, e.info.file_size, e.info.CRC)
            writer.add(e.info, e.method, e.length, e.info.file_size, data)
        writer.close()
        f.seek(position)
        tail = base64.b64encode(f.read()).decode()
    _identity(readable, [password])
    with open(header, "w", encoding="utf-8") as f:
        json.dump({"sha256": _file_sha256(source), "files": pieces, "tail": tail}, f)
    times = os.stat(source)
    check = readable + ".tmp"
    try:
        if not _rebuilt(readable, header, check, [password]):
            raise ThreemaError(tr("Wiederverschlüsseln ergibt nicht dieselbe Datei; sie bleibt verschlüsselt."))
    finally:
        _unlink(check)
    for path in (readable, header):
        os.chmod(path, 0o600)
        os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns))


def _rebuilt(readable, header, target, passwords):
    with open(header, encoding="utf-8") as f:
        info = json.load(f)
    for password in passwords:
        with zipfile.ZipFile(readable) as z, open(readable, "rb") as f, open(target, "wb") as out:
            for entry, piece in zip(aeszip.entries(z, f), info["files"], strict=True):
                out.write(base64.b64decode(piece["head"]))
                for data in aeszip.encrypted(aeszip.raw(f, entry), password, bytes.fromhex(piece["salt"]), piece["strength"]):
                    out.write(data)
            out.write(base64.b64decode(info["tail"]))
        if _file_sha256(target) == info["sha256"]:
            return True
    _unlink(target)
    return False


def _drop(base):
    _unlink(base + READABLE_SUFFIX, base + HEADER_SUFFIX)


def rebuild(base, passwords):
    """Aus ``base`` + ``.lesbar.zip`` wieder das ursprüngliche Backup bauen (bitgleich, sonst ThreemaError)."""
    if not _rebuilt(base + READABLE_SUFFIX, base + HEADER_SUFFIX, base + ".zip", passwords):
        raise ThreemaError(tr("Keines der hinterlegten Passwörter gehört zu diesem Threema-Backup."))
    _drop(base)


def change_password(base, password, known):
    """Backup mit einem anderen Passwort verschlüsseln; eines der ``known`` öffnet die Threema-ID darin."""
    readable = base + READABLE_SUFFIX
    content = _identity(readable, known)
    with zipfile.ZipFile(readable) as z, open(readable, "rb") as f, open(base + ".zip", "wb") as out:
        writer = aeszip.Writer(out, password)
        for e in aeszip.entries(z, f):
            if e.info.filename == IDENTITY:
                data = threemaid.encrypt(content, password).encode()
                writer.add(e.info, zipfile.ZIP_STORED, len(data), len(data),
                           aeszip.checked(iter([data]), zipfile.ZIP_STORED, len(data)))
            else:
                writer.add(e.info, e.method, e.length, e.info.file_size,
                           aeszip.checked(aeszip.raw(f, e), e.method, e.info.file_size, e.info.CRC))
        writer.close()
    _drop(base)


def new_password():
    """Zufälliges Passwort, das sich am Handy abtippen lässt; die Striche gehören dazu."""
    return "-".join("".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(4)) for _ in range(6))


def decrypted_backups(root):
    """Entschlüsselt abgelegte Backups unter ``root``, als Pfad ohne Endung."""
    return sorted(os.path.join(d, n.removesuffix(HEADER_SUFFIX)) for d, _, names in os.walk(root) for n in names
                  if n.endswith(HEADER_SUFFIX) and n.removesuffix(HEADER_SUFFIX) + READABLE_SUFFIX in names)


def unpack_tree(root, target):
    """Alle Backups unter ``root`` je in einen eigenen Ordner unter ``target`` auspacken; liefert ihre Anzahl."""
    found = decrypted_backups(root)
    for base in found:
        with zipfile.ZipFile(base + READABLE_SUFFIX) as z:
            z.extractall(os.path.join(target, os.path.relpath(base, root)))
    return len(found)


def encrypt_tree(root, convert):
    """Alle Backups unter ``root`` mit ``convert(pfad ohne Endung)`` wieder verschlüsseln; liefert ihre Anzahl."""
    found = decrypted_backups(root)
    for base in found:
        convert(base)
    return len(found)


def _backups(base, dirs):
    found = []
    for top in dirs:
        for directory, subdirs, names in os.walk(os.path.join(base, top)):
            subdirs[:] = [d for d in subdirs if d not in SKIPPED_DIRS]
            found += [os.path.relpath(os.path.join(directory, n), base) for n in names if BACKUP_NAME.fullmatch(n)]
    return sorted(found)


def decrypt_inbox(client_name, base, dirs, staging, passwords):
    """Threema-Backups des Eingangs nach ``staging`` entschlüsseln; der Eingang bleibt, wie er ist.

    Ergebnis: (entschlüsselte Dateien relativ zu ``staging``, ersetzte Dateien relativ zu ``base``, Hinweise).
    """
    decrypted, replaced, notes = [], [], []
    for rel in _backups(base, dirs):
        name = rel[:-len(".zip")]
        try:
            os.makedirs(os.path.join(staging, os.path.dirname(rel)), exist_ok=True)
            decrypt(os.path.join(base, rel), os.path.join(staging, name), passwords)
        except (ThreemaError, OSError) as e:
            util.log.warning(f"[{client_name}] {rel} bleibt verschlüsselt: {e}")
            notes.append(f"{os.path.basename(rel)}: {e}")
            continue
        decrypted += [name + READABLE_SUFFIX, name + HEADER_SUFFIX]
        replaced.append(rel)
    if replaced:
        util.log.info(f"[{client_name}] {len(replaced)} Threema-Backup(s) für das Archiv entschlüsselt.")
    return decrypted, replaced, notes
