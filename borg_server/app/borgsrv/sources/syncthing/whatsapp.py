# SPDX-License-Identifier: GPL-3.0-or-later
"""WhatsApp-Backups (``*.crypt15``) entschlüsseln und für WhatsApp wieder verschlüsseln.

Aufbau einer Datei (nach wa-crypt-tools, https://github.com/ElDavoo/wa-crypt-tools): Länge des Kopfs
(1 Byte), bei der Chat-Datenbank ein Byte 0x01, der Kopf (Protobuf mit dem IV), der Inhalt mit
AES-256-GCM, die GCM-Prüfsumme (16 Bytes) und meist MD5 über alles davor. Der Inhalt ist in der Regel
mit zlib gepackt. Der AES-Schlüssel wird aus dem 64-stelligen Schlüssel abgeleitet.

Entschlüsselt liegt neben ``msgstore.db`` die Datei ``msgstore.db.crypt15-kopf.json`` mit dem
ursprünglichen Kopf. Er enthält keine Chats und keinen Schlüssel, aber alles, was WhatsApp beim
Wiederherstellen im Kopf erwartet. Beide Dateien entstehen erst, wenn die GCM-Prüfsumme stimmt.
"""

import hashlib
import hmac
import json
import os
import secrets
import zlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ... import util
from ...i18n import tr

SUFFIX = ".crypt15"
HEADER_SUFFIX = ".crypt15-kopf.json"
KEY_PURPOSE = b"backup encryption"
IV_FIELD = 3
IV_LENGTH = 16
TAG_LENGTH = 16
MD5_LENGTH = 16
CHUNK = 1024 * 1024
SKIPPED_DIRS = (".stfolder", ".stversions")


class WhatsAppError(Exception):
    """Datei lässt sich nicht entschlüsseln; die Meldung ist für den Nutzer gedacht."""


class _WrongKey(Exception):
    pass


def _aes_key(key):
    private = hmac.new(bytes(32), key, hashlib.sha256).digest()
    return hmac.new(private, KEY_PURPOSE + b"\x01", hashlib.sha256).digest()


def _varint(data, pos):
    value = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7


def _fields(data, pos, end):
    while pos < end:
        tag, pos = _varint(data, pos)
        wire = tag & 7
        if wire == 0:
            _, following = _varint(data, pos)
        elif wire == 2:
            length, pos = _varint(data, pos)
            following = pos + length
        elif wire in (1, 5):
            following = pos + (8 if wire == 1 else 4)
        else:
            raise ValueError("wire type")
        if following > end:
            raise ValueError("length")
        yield tag >> 3, pos, following
        pos = following


def _iv_position(header):
    start = 2 if header[1:2] == b"\x01" else 1
    for number, pos, end in _fields(header, start, len(header)):
        if number == IV_FIELD:
            for inner, inner_pos, inner_end in _fields(header, pos, end):
                if inner == 1 and inner_end - inner_pos == IV_LENGTH:
                    return inner_pos
    raise ValueError("iv")


def _read_header(f):
    first = f.read(2)
    if len(first) < 2:
        raise WhatsAppError(tr("Die Datei ist leer oder abgeschnitten."))
    header = first + f.read(first[0] if first[1] == 1 else first[0] - 1)
    try:
        return header, _iv_position(header)
    except (ValueError, IndexError) as e:
        raise WhatsAppError(tr("Unbekanntes Format (kein Ende-zu-Ende-verschlüsseltes WhatsApp-Backup).")) from e


def _chunks(f, length):
    while length:
        data = f.read(min(CHUNK, length))
        if not data:
            raise WhatsAppError(tr("Die Datei ist leer oder abgeschnitten."))
        length -= len(data)
        yield data


def _has_md5(path, size):
    digest = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as f:
        for data in _chunks(f, size - MD5_LENGTH):
            digest.update(data)
        return digest.digest() == f.read()


def _is_zlib(start):
    return len(start) >= 2 and start[0] == 0x78 and int.from_bytes(start[:2], "big") % 31 == 0


def _decrypt_with(key, source, target, layout):
    header, iv_at, body_length, tag_at = layout
    with open(source, "rb") as f, open(target, "wb") as out:
        f.seek(tag_at)
        tag = f.read(TAG_LENGTH)
        f.seek(len(header))
        cipher = Cipher(algorithms.AES(_aes_key(key)), modes.GCM(header[iv_at:iv_at + IV_LENGTH], tag)).decryptor()
        unpack = None
        compressed = False
        try:
            for i, data in enumerate(_chunks(f, body_length)):
                plain = cipher.update(data)
                if i == 0 and _is_zlib(plain):
                    unpack, compressed = zlib.decompressobj(), True
                out.write(unpack.decompress(plain) if unpack else plain)
            cipher.finalize()
        except (InvalidTag, zlib.error) as e:
            raise _WrongKey from e
        if unpack:
            out.write(unpack.flush())
            if not unpack.eof or unpack.unused_data:
                raise WhatsAppError(tr("Der gepackte Inhalt ist unvollständig."))
    return compressed


def decrypt(source, target, keys):
    """``source`` mit dem ersten passenden Schlüssel nach ``target`` entschlüsseln, samt Kopfdatei daneben."""
    size = os.path.getsize(source)
    with open(source, "rb") as f:
        header, iv_at = _read_header(f)
    if size < len(header) + TAG_LENGTH:
        raise WhatsAppError(tr("Die Datei ist leer oder abgeschnitten."))
    md5 = size >= len(header) + TAG_LENGTH + MD5_LENGTH and _has_md5(source, size)
    tag_at = size - TAG_LENGTH - (MD5_LENGTH if md5 else 0)
    layout = header, iv_at, tag_at - len(header), tag_at
    try:
        compressed = _first_match(keys, source, target, layout)
    except BaseException:
        _unlink(target)
        raise
    with open(target + HEADER_SUFFIX, "w", encoding="utf-8") as f:
        json.dump({"kopf": header.hex(), "gepackt": compressed, "md5": md5}, f)
    times = os.stat(source)
    for path in (target, target + HEADER_SUFFIX):
        os.chmod(path, 0o600)
        os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns))


def _first_match(keys, source, target, layout):
    for key in keys:
        try:
            return _decrypt_with(key, source, target, layout)
        except _WrongKey:
            continue
    raise WhatsAppError(tr("Der hinterlegte Schlüssel passt nicht, oder die Datei ist beschädigt."))


def _unlink(path):
    if os.path.exists(path):
        os.unlink(path)


def encrypt(plain, target, key):
    """Entschlüsselt abgelegte Datei ``plain`` (samt Kopfdatei) für WhatsApp mit ``key`` nach ``target`` verschlüsseln."""
    with open(plain + HEADER_SUFFIX, encoding="utf-8") as f:
        info = json.load(f)
    header = bytearray.fromhex(info["kopf"])
    iv = secrets.token_bytes(IV_LENGTH)
    iv_at = _iv_position(bytes(header))
    header[iv_at:iv_at + IV_LENGTH] = iv
    cipher = Cipher(algorithms.AES(_aes_key(key)), modes.GCM(iv)).encryptor()
    pack = zlib.compressobj() if info["gepackt"] else None
    digest = hashlib.md5(usedforsecurity=False)
    with open(plain, "rb") as f, open(target, "wb") as out:
        def put(data):
            digest.update(data)
            out.write(data)

        put(bytes(header))
        while data := f.read(CHUNK):
            put(cipher.update(pack.compress(data) if pack else data))
        if pack:
            put(cipher.update(pack.flush()))
        cipher.finalize()
        put(cipher.tag)
        if info["md5"]:
            out.write(digest.digest())


def _decrypted_in(root):
    headers = [os.path.join(directory, name) for directory, _, names in os.walk(root) for name in names
               if name.endswith(HEADER_SUFFIX)]
    plains = [header[:-len(HEADER_SUFFIX)] for header in headers]
    return [p for p in plains if os.path.isfile(p) and not os.path.islink(p)]


def encrypt_tree(root, key):
    """Alle entschlüsselt abgelegten Dateien unter ``root`` durch verschlüsselte ersetzen; liefert ihre Anzahl."""
    found = _decrypted_in(root)
    for plain in found:
        encrypt(plain, plain + SUFFIX, key)
        os.unlink(plain)
        os.unlink(plain + HEADER_SUFFIX)
    return len(found)


def drop_headers(root):
    """Nur die lesbaren Dateien unter ``root`` behalten, ohne Kopfdateien; liefert ihre Anzahl."""
    found = _decrypted_in(root)
    for plain in found:
        os.unlink(plain + HEADER_SUFFIX)
    return len(found)


def backups(base, dirs):
    """Alle ``*.crypt15`` unter ``dirs``, relativ zu ``base``."""
    found = []
    for top in dirs:
        for directory, subdirs, names in os.walk(os.path.join(base, top)):
            subdirs[:] = [d for d in subdirs if d not in SKIPPED_DIRS]
            paths = (os.path.join(directory, n) for n in names if n.endswith(SUFFIX) and not n.startswith("."))
            found += [os.path.relpath(p, base) for p in paths if os.path.isfile(p) and not os.path.islink(p)]
    return sorted(found)


def decrypt_inbox(client_name, base, dirs, staging, keys):
    """WhatsApp-Backups des Eingangs nach ``staging`` entschlüsseln; der Eingang bleibt, wie er ist.

    Ergebnis: (entschlüsselte Dateien relativ zu ``staging``, ersetzte Dateien relativ zu ``base``, Hinweise).
    """
    decrypted, replaced, notes = [], [], []
    for rel in backups(base, dirs):
        plain = rel[:-len(SUFFIX)]
        target = os.path.join(staging, plain)
        try:
            if any(os.path.lexists(os.path.join(base, plain + s)) for s in ("", HEADER_SUFFIX)):
                raise WhatsAppError(tr("Daneben liegt schon eine unverschlüsselte Datei."))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            decrypt(os.path.join(base, rel), target, keys)
        except (WhatsAppError, OSError) as e:
            _unlink(target + HEADER_SUFFIX)
            util.log.warning(f"[{client_name}] {rel} bleibt verschlüsselt: {e}")
            notes.append(f"{os.path.basename(rel)}: {e}")
            continue
        decrypted += [plain, plain + HEADER_SUFFIX]
        replaced.append(rel)
    if replaced:
        util.log.info(f"[{client_name}] {len(replaced)} WhatsApp-Backup(s) für das Archiv entschlüsselt.")
    return decrypted, replaced, notes
