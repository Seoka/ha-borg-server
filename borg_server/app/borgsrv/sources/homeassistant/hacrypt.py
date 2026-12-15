# SPDX-License-Identifier: GPL-3.0-or-later
"""Verschlüsselte innere Archive der HA-Backups (SecureTar v2 und v3).

Home Assistant verschlüsselt jedes innere ``*.tar.gz`` einzeln; das äußere tar
und ``backup.json`` bleiben lesbar. ``KeyRing`` hält die Schlüssel eines
HA-Clients, findet den passenden für ein inneres Archiv, liefert dessen
Klartext und verschlüsselt neu gepackte innere Archive wieder mit demselben
Schlüssel und derselben SecureTar-Version.
"""

import secrets
import string
import struct

from securetar import (
    InvalidPasswordError,
    SecureTarEncryptStream,
    SecureTarError,
    SecureTarHeader,
    SecureTarRootKeyContext,
)

from ...i18n import tr
from . import hakeys

MAGIC = b"SecureTar"
SUPPORTED_VERSIONS = (2, 3)
FILE_ID = struct.Struct("!9sB6s")
V3_ROOT_SALTS = 32
GZIP_MAGIC = b"\x1f\x8b\x08"
TAR_MAGIC = b"ustar"
TAR_MAGIC_OFFSET = 257
PROBE_SIZE = 512
NEW_KEY_GROUPS = 7
NEW_KEY_GROUP_LENGTH = 4
NEW_KEY_ALPHABET = string.ascii_uppercase + string.digits


class MissingKey(Exception):
    """Für ein verschlüsseltes inneres Archiv ist kein passender Schlüssel hinterlegt."""


def version_of(fileobj):
    """SecureTar-Version eines inneren Archivs (2 oder 3), sonst None; liest den Anfang von ``fileobj``."""
    head = fileobj.read(FILE_ID.size)
    if len(head) < FILE_ID.size:
        return None
    magic, version, _ = FILE_ID.unpack(head)
    return version if magic == MAGIC and version in SUPPORTED_VERSIONS else None


def _looks_like_tar(data):
    return data.startswith(GZIP_MAGIC) or data[TAR_MAGIC_OFFSET:TAR_MAGIC_OFFSET + len(TAR_MAGIC)] == TAR_MAGIC


class KeyRing:
    """Schlüssel eines HA-Clients; Schlüsselableitungen werden je Backup nur einmal gerechnet."""

    def __init__(self, keys):
        self._keys = {hakeys.fingerprint(k): k for k in keys}
        self._read_contexts = {}
        self._write_contexts = {}

    def __bool__(self):
        return bool(self._keys)

    def has(self, key_fingerprint):
        """Ist der Schlüssel mit diesem Fingerabdruck hinterlegt?"""
        return key_fingerprint in self._keys

    def find(self, open_member, size):
        """Fingerabdruck des Schlüssels, der das innere Archiv (``size`` Bytes) öffnet, sonst None.

        ``open_member`` liefert bei jedem Aufruf einen frischen Stream des verschlüsselten Archivs.
        """
        for key_fingerprint in self._keys:
            if self._opens(key_fingerprint, open_member(), size):
                return key_fingerprint
        return None

    def _opens(self, key_fingerprint, fileobj, size):
        try:
            reader = self.decrypted(key_fingerprint, fileobj, size)
            return _looks_like_tar(reader.read(PROBE_SIZE))
        except (InvalidPasswordError, SecureTarError, ValueError):
            return False

    def decrypted(self, key_fingerprint, fileobj, size):
        """Klartext-Stream (read) des verschlüsselten inneren Archivs ``fileobj`` mit ``size`` Bytes."""
        header = SecureTarHeader.from_bytes(fileobj)
        if header.version not in SUPPORTED_VERSIONS:
            raise ValueError(tr("SecureTar-Version {version} wird nicht unterstützt.", version=header.version))
        context = self._read_context(key_fingerprint, header)
        material = context.restore_key_material(header)
        return context.stream_factory.create_decrypt_reader(fileobj, material, size - header.size,
                                                            header.plaintext_size)

    def _read_context(self, key_fingerprint, header):
        salts = header.cipher_initialization[:V3_ROOT_SALTS] if header.version == 3 else b""
        cache_key = (key_fingerprint, header.version, salts)
        if cache_key not in self._read_contexts:
            self._read_contexts[cache_key] = SecureTarRootKeyContext(self._key(key_fingerprint))
        return self._read_contexts[cache_key]

    def encrypted(self, key_fingerprint, version, source, plaintext_size):
        """Kontextmanager: verschlüsselter Stream (read, ``ciphertext_size``) des Klartexts ``source``."""
        cache_key = (key_fingerprint, version)
        if cache_key not in self._write_contexts:
            self._write_contexts[cache_key] = SecureTarRootKeyContext(self._key(key_fingerprint))
        return SecureTarEncryptStream(source, create_version=version, derived_key_id=None,
                                      plaintext_size=plaintext_size,
                                      root_key_context=self._write_contexts[cache_key])

    def _key(self, key_fingerprint):
        if key_fingerprint not in self._keys:
            raise MissingKey(tr("Für dieses Backup ist der HA-Backup-Schlüssel nicht (mehr) hinterlegt."))
        return self._keys[key_fingerprint]


class NewKeyRing(KeyRing):
    """Verschlüsselt jedes innere Archiv mit einem neuen Schlüssel statt mit dem, mit dem es ankam."""

    def __init__(self, key):
        super().__init__([key])
        self._new_key = key

    def has(self, key_fingerprint):
        """Jeder ursprüngliche Schlüssel wird durch den neuen ersetzt."""
        return True

    def _key(self, key_fingerprint):
        return self._new_key


def new_key():
    """Neuer Backup-Schlüssel im Format von Home Assistant (sieben Vierergruppen)."""
    return "-".join("".join(secrets.choice(NEW_KEY_ALPHABET) for _ in range(NEW_KEY_GROUP_LENGTH))
                    for _ in range(NEW_KEY_GROUPS))


def keyring_for(client):
    """KeyRing mit allen hinterlegten Schlüsseln des HA-Clients."""
    return KeyRing(hakeys.keys(client))
