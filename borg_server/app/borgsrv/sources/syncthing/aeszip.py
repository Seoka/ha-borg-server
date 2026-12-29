# SPDX-License-Identifier: GPL-3.0-or-later
"""Zip-Dateien mit AES-Verschlüsselung (WinZip AE-1/AE-2) auf Ebene der gepackten Daten lesen und schreiben.

Pythons ``zipfile`` kennt diese Verschlüsselung nicht, 7z packt beim Umwandeln neu. Hier bleiben die gepackten Daten
unangetastet, damit sich aus der entschlüsselten Datei wieder genau das Original bauen lässt.
Format: https://www.winzip.com/en/support/aes-encryption/ und PKWARE APPNOTE.
"""

import hashlib
import hmac
import secrets
import struct
import zipfile
import zlib
from dataclasses import dataclass

from Cryptodome.Cipher import AES
from Cryptodome.Util import Counter

AES_METHOD = 99
AES_EXTRA = 0x9901
SALT_LENGTHS = {1: 8, 2: 12, 3: 16}
STRONGEST = 3
CHECK_LENGTH = 2
MAC_LENGTH = 10
ITERATIONS = 1000
ENCRYPTED_FLAG = 0x1
UTF8_FLAG = 0x800
LIMIT_32 = 0xFFFFFFFF
LIMIT_16 = 0xFFFF
CHUNK = 1024 * 1024


class WrongPassword(ValueError):
    """Kennwort passt nicht oder die Daten sind beschädigt."""


@dataclass
class Entry:
    """Eine Datei in der Zip-Datei: Kopfdaten und Lage der gepackten (ohne Salz und Prüfwerte) Daten."""

    info: zipfile.ZipInfo
    method: int
    strength: int
    start: int
    length: int

    @property
    def salt_length(self):
        return SALT_LENGTHS.get(self.strength, 0)


class Keystream:
    """AES-Schlüsselstrom und Prüfsumme für eine Datei in der Zip-Datei."""

    def __init__(self, password, salt, strength=STRONGEST):
        size = 2 * SALT_LENGTHS[strength]
        keys = hashlib.pbkdf2_hmac("sha1", password.encode(), salt, ITERATIONS, 2 * size + CHECK_LENGTH)
        self.check = keys[2 * size:]
        self._cipher = AES.new(keys[:size], AES.MODE_CTR, counter=Counter.new(128, little_endian=True))
        self._mac = hmac.new(keys[size:2 * size], digestmod=hashlib.sha1)

    def encrypt(self, data):
        data = self._cipher.encrypt(data)
        self._mac.update(data)
        return data

    def decrypt(self, data):
        self._mac.update(data)
        return self._cipher.decrypt(data)

    def mac(self):
        return self._mac.digest()[:MAC_LENGTH]


def _aes_extra(extra):
    while len(extra) >= 4:
        kind, length = struct.unpack_from("<HH", extra)
        if kind == AES_EXTRA and length >= 7:
            return struct.unpack_from("<BH", extra, 8)
        extra = extra[4 + length:]
    raise ValueError("aes extra")


def entries(archive, f):
    """Alle Dateien der geöffneten ``zipfile.ZipFile`` in der Reihenfolge, in der sie in der Datei ``f`` liegen."""
    found = []
    for info in sorted(archive.infolist(), key=lambda i: i.header_offset):
        f.seek(info.header_offset)
        header = f.read(30)
        if len(header) != 30 or header[:4] != b"PK\x03\x04":
            raise ValueError("local header")
        start = info.header_offset + 30 + sum(struct.unpack_from("<HH", header, 26))
        method, strength, length = info.compress_type, 0, info.compress_size
        if method == AES_METHOD:
            strength, method = _aes_extra(info.extra)
            start += SALT_LENGTHS[strength] + CHECK_LENGTH
            length -= SALT_LENGTHS[strength] + CHECK_LENGTH + MAC_LENGTH
        elif info.flag_bits & ENCRYPTED_FLAG:
            raise ValueError("zip encryption")
        if length < 0 or method not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError("method")
        found.append(Entry(info, method, strength, start, length))
    return found


def raw(f, entry):
    """Gepackte Daten eines Eintrags, wie sie in der Datei stehen."""
    f.seek(entry.start)
    left = entry.length
    while left:
        data = f.read(min(CHUNK, left))
        if not data:
            raise ValueError("truncated")
        left -= len(data)
        yield data


def salt(f, entry):
    """Salz eines verschlüsselten Eintrags."""
    f.seek(entry.start - CHECK_LENGTH - entry.salt_length)
    return f.read(entry.salt_length)


def decrypted(f, entry, password):
    """Gepackte Daten eines verschlüsselten Eintrags entschlüsselt; am Ende mit geprüfter Prüfsumme."""
    stream = Keystream(password, salt(f, entry), entry.strength)
    if f.read(CHECK_LENGTH) != stream.check:
        raise WrongPassword("password")
    for data in raw(f, entry):
        yield stream.decrypt(data)
    if not hmac.compare_digest(f.read(MAC_LENGTH), stream.mac()):
        raise WrongPassword("mac")


def encrypted(chunks, password, new_salt, strength=STRONGEST):
    """Gepackte Daten verschlüsselt, wie sie in der Zip-Datei stehen: Salz, Prüfwert, Daten, Prüfsumme."""
    stream = Keystream(password, new_salt, strength)
    yield new_salt + stream.check
    for data in chunks:
        yield stream.encrypt(data)
    yield stream.mac()


def checked(chunks, method, size, crc=None):
    """Gepackte Daten durchreichen und dabei auspacken: Länge und CRC müssen stimmen. Rückgabewert ist die CRC."""
    unpack = zlib.decompressobj(-15) if method == zipfile.ZIP_DEFLATED else None
    actual_crc = actual_size = 0
    for data in chunks:
        plain = data
        if unpack:
            plain = unpack.decompress(data, CHUNK)
            while unpack.unconsumed_tail:
                actual_crc, actual_size = zlib.crc32(plain, actual_crc), actual_size + len(plain)
                plain = unpack.decompress(unpack.unconsumed_tail, CHUNK)
        actual_crc, actual_size = zlib.crc32(plain, actual_crc), actual_size + len(plain)
        yield data
    if unpack:
        plain = unpack.flush()
        actual_crc, actual_size = zlib.crc32(plain, actual_crc), actual_size + len(plain)
    if actual_size != size or (crc and crc != actual_crc) or (unpack and not unpack.eof):
        raise ValueError("content")
    return actual_crc


class Writer:
    """Zip-Datei aus schon gepackten Daten schreiben, wahlweise mit Kennwort (AE-2, AES-256)."""

    def __init__(self, out, password=None):
        self.out = out
        self.password = password
        self.directory = []

    def add(self, info, method, length, size, chunks):
        """Datei mit ``length`` gepackten Bytes anhängen; ``chunks`` liefert als Rückgabewert die CRC (``checked``)."""
        offset = self.out.tell()
        self.out.write(self._header(info, method, length, size, 0))
        crc = None

        def source():
            nonlocal crc
            crc = yield from chunks
        data = source()
        if self.password is not None:
            data = encrypted(data, self.password, secrets.token_bytes(SALT_LENGTHS[STRONGEST]))
        for part in data:
            self.out.write(part)
        end = self.out.tell()
        self.out.seek(offset)
        self.out.write(self._header(info, method, length, size, crc))
        self.out.seek(end)
        self.directory.append((info, method, length, size, crc, offset))

    def _fields(self, info, method, length, size, crc):
        name = info.filename.encode()
        flags, extra = UTF8_FLAG, b""
        if self.password is not None:
            flags |= ENCRYPTED_FLAG
            extra = struct.pack("<HHH2sBH", AES_EXTRA, 7, 2, b"AE", STRONGEST, method)
            method, crc = AES_METHOD, 0
            length += SALT_LENGTHS[STRONGEST] + CHECK_LENGTH + MAC_LENGTH
        year, month, day, hour, minute, second = info.date_time
        date = (year - 1980) << 9 | month << 5 | day
        clock = hour << 11 | minute << 5 | second // 2
        return name, flags, method, clock, date, crc, length, size, extra

    def _header(self, info, method, length, size, crc):
        name, flags, method, clock, date, crc, length, size, extra = self._fields(info, method, length, size, crc)
        version = 51 if self.password is not None else 20
        if max(length, size) >= LIMIT_32:
            extra += struct.pack("<HHQQ", 1, 16, size, length)
            length = size = LIMIT_32
            version = max(version, 45)
        return struct.pack("<4s5H3I2H", b"PK\x03\x04", version, flags, method, clock, date, crc, length, size,
                           len(name), len(extra)) + name + extra

    def _directory_entry(self, info, method, length, size, crc, offset):
        name, flags, method, clock, date, crc, length, size, extra = self._fields(info, method, length, size, crc)
        version = 51 if self.password is not None else 20
        large = [v for v in (size, length, offset) if v >= LIMIT_32]
        if max(length, size) >= LIMIT_32:
            large = [size, length] + ([offset] if offset >= LIMIT_32 else [])
            length = size = LIMIT_32
        if large:
            extra += struct.pack(f"<HH{len(large)}Q", 1, 8 * len(large), *large)
            version = max(version, 45)
        return struct.pack("<4s6H3I5H2I", b"PK\x01\x02", version, version, flags, method, clock, date, crc, length, size,
                           len(name), len(extra), 0, 0, 0, info.external_attr, min(offset, LIMIT_32)) + name + extra

    def close(self):
        """Inhaltsverzeichnis schreiben."""
        start = self.out.tell()
        for entry in self.directory:
            self.out.write(self._directory_entry(*entry))
        end, count = self.out.tell(), len(self.directory)
        if count >= LIMIT_16 or end >= LIMIT_32:
            self.out.write(struct.pack("<4sQ2H2I4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, count, count, end - start, start))
            self.out.write(struct.pack("<4sIQI", b"PK\x06\x07", 0, end, 1))
        self.out.write(struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, min(count, LIMIT_16), min(count, LIMIT_16),
                                   min(end - start, LIMIT_32), min(start, LIMIT_32), 0))
