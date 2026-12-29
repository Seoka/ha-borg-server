# SPDX-License-Identifier: GPL-3.0-or-later
"""Export der Threema-ID (Datei ``identity`` im Daten-Backup): mit einem anderen Kennwort verschlüsseln.

Beide Formate nach https://github.com/threema-ch/threema-android (libthreema, ``id_backup``). Geschrieben wird das
ältere, das auch Threema selbst schreibt; Threema liest beide.
"""

import base64
import binascii
import hashlib
import secrets
import struct

from Cryptodome.Cipher import Salsa20
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

SALT_LENGTH = 8
CONTENT_LENGTH = 40
CHECK_LENGTH = 2
TAG_LENGTH = 16
OLD_LENGTH = SALT_LENGTH + CONTENT_LENGTH + CHECK_LENGTH
ARGON_VERSION = b"\x01"
ARGON_LENGTH = 1 + SALT_LENGTH + CONTENT_LENGTH + TAG_LENGTH
ITERATIONS = 100_000
SIGMA = struct.unpack("<4I", b"expand 32-byte k")


def _xsalsa20(key, data):
    block = struct.unpack("<16I", Salsa20.new(key, bytes(8)).encrypt(bytes(64)))
    constants = [(block[i] - c) & 0xFFFFFFFF for i, c in zip((0, 5, 10, 15), SIGMA, strict=True)]
    return Salsa20.new(struct.pack("<8I", *constants, *block[6:10]), bytes(8)).encrypt(data)


def _old_key(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS, 32)


def _argon_key(password, salt):
    return Argon2id(salt=salt, length=32, iterations=8, lanes=1, memory_cost=128 * 1024).derive(password.encode())


def _check(content):
    return hashlib.sha256(content).digest()[:CHECK_LENGTH]


def decrypt(text, password):
    """Threema-ID und geheimer Schlüssel (40 Bytes) aus dem Export; ValueError bei falschem Kennwort oder Format."""
    try:
        data = base64.b32decode(text.strip().replace("-", ""))
    except binascii.Error as e:
        raise ValueError("identity") from e
    if len(data) == OLD_LENGTH:
        content = _xsalsa20(_old_key(password, data[:SALT_LENGTH]), data[SALT_LENGTH:])
        if _check(content[:CONTENT_LENGTH]) == content[CONTENT_LENGTH:]:
            return content[:CONTENT_LENGTH]
    elif len(data) == ARGON_LENGTH and data[:1] == ARGON_VERSION:
        head = data[:1 + SALT_LENGTH]
        try:
            return ChaCha20Poly1305(_argon_key(password, head[1:])).decrypt(bytes(12), data[len(head):], head)
        except InvalidTag as e:
            raise ValueError("identity") from e
    raise ValueError("identity")


def encrypt(content, password):
    """Export der Threema-ID mit dem Kennwort ``password`` (Gegenstück zu ``decrypt``)."""
    salt = secrets.token_bytes(SALT_LENGTH)
    text = base64.b32encode(salt + _xsalsa20(_old_key(password, salt), content + _check(content))).decode()
    return "-".join(text[i:i + 4] for i in range(0, len(text), 4))
