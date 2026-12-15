# SPDX-License-Identifier: GPL-3.0-or-later
"""Sicherungsdateien einer FRITZ!Box (``*.export``) entschlüsseln und mit neuem Kennwort wieder verschlüsseln.

In der Datei sind nur einzelne Werte verschlüsselt (``$$$$`` und Base32 mit den
Ziffern 1–6): 16 Byte IV, dann AES-256-CBC über MD5-Prüfwert (4 Byte), Länge
(4 Byte, big endian), Wert mit Nullbyte und zufälligen Füllbytes (mindestens 32 Byte, auf
16 aufgerundet); nach dem Chiffrat bis zu 4 Füllbytes, damit Base32 aufgeht. Den Schlüssel dafür trägt
die Kopfzeile ``Password=`` selbst, verschlüsselt mit dem MD5 des Kennworts aus
dem Push-Service. Am Ende steht eine CRC32 über Kopf und Dateien.

Beim Ablegen prüft die App, dass das Wiederverschlüsseln mit demselben Kennwort,
Schlüssel und denselben IVs bitgleich die angekommene Datei ergibt; nur dann legt
sie die entschlüsselte Fassung ab:

* ``<name>`` – lesbar, alle Werte im Klartext, Prüfsumme angepasst
* ``<name>.vorlage`` – die Datei mit Platzhaltern statt der verschlüsselten Werte
* ``<name>.werte.json`` – die Klartext-Werte in der Reihenfolge der Platzhalter

Aus Vorlage und Werten baut ``with_new_password`` eine gültige, mit einem neuen
Kennwort verschlüsselte Sicherungsdatei für die Box.
"""

import base64
import hashlib
import json
import os
import re
import secrets
import string
import zlib

from Cryptodome.Cipher import AES

from ...i18n import tr

PREFIX = "$$$$"
SECRET_RE = re.compile(r"\$\$\$\$([A-Z1-6]+)")
PLACEHOLDER = "$$$$#{}#"
PLACEHOLDER_RE = re.compile(r"\$\$\$\$#(\d+)#")
HEADER_SUFFIX = " CONFIGURATION EXPORT"
END_RE = re.compile(r"^\*\*\*\* END OF EXPORT ([0-9A-F]{8}) \*\*\*\*$")
PASSWORD_LINE = "Password="
TEMPLATE_SUFFIX = ".vorlage"
VALUES_SUFFIX = ".werte.json"
FROM_FRITZ = str.maketrans("123456", "234567")
TO_FRITZ = str.maketrans("234567", "123456")
MIN_BLOCK = 32
NEW_PASSWORD_LENGTH = 20
NEW_PASSWORD_ALPHABET = "".join(c for c in string.ascii_letters + string.digits if c not in "0O1lI")


class ExportError(ValueError):
    """Sicherungsdatei unbrauchbar oder Kennwort falsch; die Meldung ist für den Nutzer gedacht."""


def is_export(data):
    """Sieht ``data`` wie eine Sicherungsdatei einer FRITZ!Box aus?"""
    first = data[:200].split(b"\n", 1)[0].rstrip(b"\r")
    return first.startswith(b"**** ") and first.endswith(HEADER_SUFFIX.encode())


def _b32decode(text):
    padded = text.translate(FROM_FRITZ) + "=" * (-len(text) % 8)
    return base64.b32decode(padded)


def _b32encode(data):
    return base64.b32encode(data).decode().rstrip("=").translate(TO_FRITZ)


def _bootstrap_key(password):
    return hashlib.md5(password.encode()).digest() + bytes(16)


def _decode(token, key):
    raw = _b32decode(token)
    extra = raw[len(raw) - len(raw) % 16:]
    raw = raw[:len(raw) - len(raw) % 16]
    if len(raw) < 32:
        raise ExportError(tr("Verschlüsselter Wert zu kurz."))
    iv, ciphertext = raw[:16], raw[16:]
    plain = AES.new(key, AES.MODE_CBC, iv).decrypt(ciphertext)
    check, rest = plain[:4], plain[4:]
    if hashlib.md5(rest).digest()[:4] != check:
        raise ExportError(tr("Kennwort der Sicherungsdatei passt nicht."))
    length = int.from_bytes(rest[:4], "big")
    if length > len(rest) - 4:
        raise ExportError(tr("Verschlüsselter Wert hat eine falsche Länge."))
    return iv, rest[4:4 + length], (rest[4 + length:], extra)


def _encode(data, key, iv=None, filler=None):
    if filler is None:
        size = max(MIN_BLOCK, len(data) + 8 + (-(len(data) + 8) % 16))
        padding = secrets.token_bytes(size - len(data) - 8)
        extra = secrets.token_bytes(-(16 + size) % 5)
    else:
        padding, extra = filler
    body = len(data).to_bytes(4, "big") + data + padding
    iv = iv or secrets.token_bytes(16)
    ciphertext = AES.new(key, AES.MODE_CBC, iv).encrypt(hashlib.md5(body).digest()[:4] + body)
    return PREFIX + _b32encode(iv + ciphertext + extra)


def _split(text):
    lines = text.split("\n")
    first = lines[0].rstrip("\r")
    if not first.startswith("**** ") or not first.endswith(HEADER_SUFFIX):
        raise ExportError(tr("Keine Sicherungsdatei einer FRITZ!Box."))
    return lines


def checksum(text):
    """CRC32 der Sicherungsdatei, wie sie in der letzten Zeile steht."""
    lines = _split(text)
    crc = 0
    i = 1
    while i < len(lines) and not lines[i].startswith("**** "):
        key, _, value = lines[i].rstrip("\r").partition("=")
        crc = zlib.crc32(key.encode() + value.encode() + b"\0", crc)
        i += 1
    while i < len(lines):
        line = lines[i].rstrip("\r")
        if END_RE.match(line):
            return crc
        kind, _, name = line[5:].partition(":")
        if kind not in ("CFGFILE", "B64FILE"):
            raise ExportError(tr("Unbekannter Abschnitt: {line}", line=line[:40]))
        body = []
        i += 1
        while i < len(lines) and lines[i].rstrip("\r") != "**** END OF FILE ****":
            body.append(lines[i].rstrip("\r"))
            i += 1
        crc = zlib.crc32(name.encode() + b"\0", crc)
        if kind == "CFGFILE":
            content = "\n".join(line.replace("\\\\", "\\") for line in body)
            crc = zlib.crc32(content.encode("latin-1"), crc)
        else:
            crc = zlib.crc32(base64.b64decode("".join(body)), crc)
        i += 1
    raise ExportError(tr("Ende der Sicherungsdatei fehlt."))


def _with_checksum(text):
    crc = checksum(text)
    return re.sub(r"\*\*\*\* END OF EXPORT [0-9A-F]{8} \*\*\*\*", f"**** END OF EXPORT {crc:08X} ****", text, count=1)


def _password_line(lines):
    for i, line in enumerate(lines):
        if line.startswith("**** ") and i:
            break
        if line.startswith(PASSWORD_LINE):
            return i
    raise ExportError(tr("Die Sicherungsdatei hat kein Kennwort (Kopfzeile Password= fehlt)."))


def decrypt(data, password):
    """Sicherungsdatei mit dem Kennwort öffnen. Liefert (lesbar, vorlage, werte) als Texte und Liste.

    Prüft vorher, dass das Wiederverschlüsseln bitgleich ``data`` ergibt.
    """
    text = data.decode("latin-1")
    lines = _split(text)
    if f"**** END OF EXPORT {checksum(text):08X} ****" not in text:
        raise ExportError(tr("Prüfsumme der Sicherungsdatei stimmt nicht."))
    p = _password_line(lines)
    header_token = SECRET_RE.fullmatch(lines[p][len(PASSWORD_LINE):].rstrip("\r"))
    if not header_token:
        raise ExportError(tr("Kopfzeile Password= hat ein unbekanntes Format."))
    header_iv, key_material, header_filler = _decode(header_token.group(1), _bootstrap_key(password))
    key = key_material[:16] + bytes(16)
    values, ivs, fillers = [], [], []
    body_start = len("\n".join(lines[:p + 1]))
    head, body = text[:body_start], text[body_start:]

    def take(match):
        iv, plain, filler = _decode(match.group(1), key)
        if not plain.endswith(b"\0"):
            raise ExportError(tr("Verschlüsselter Wert ohne Abschluss."))
        values.append(plain[:-1].decode("latin-1"))
        ivs.append(iv)
        fillers.append(filler)
        return PLACEHOLDER.format(len(values) - 1)

    template = head + SECRET_RE.sub(take, body)
    again = _fill(template, values, key, password, key_material, ivs, fillers, header_iv, header_filler)
    if again.encode("latin-1") != data:
        raise ExportError(tr("Wiederverschlüsseln ergibt nicht dieselbe Datei; sie bleibt verschlüsselt."))
    readable = _with_checksum(PLACEHOLDER_RE.sub(lambda m: values[int(m.group(1))].replace("\\", "\\\\"), template))
    return readable, template, values


def _fill(template, values, key, password, key_material, ivs=None, fillers=None, header_iv=None,
          header_filler=None):
    lines = template.split("\n")
    p = _password_line(lines)
    ending = "\r" if lines[p].endswith("\r") else ""
    header = _encode(key_material, _bootstrap_key(password), header_iv, header_filler)
    lines[p] = PASSWORD_LINE + header + ending
    text = "\n".join(lines)

    def put(match):
        i = int(match.group(1))
        return _encode(values[i].encode("latin-1") + b"\0", key, ivs[i] if ivs else None,
                       fillers[i] if fillers else None)

    return PLACEHOLDER_RE.sub(put, text) if ivs else _with_checksum(PLACEHOLDER_RE.sub(put, text))


def new_password():
    """Zufälliges Kennwort für eine neu verschlüsselte Sicherungsdatei."""
    return "".join(secrets.choice(NEW_PASSWORD_ALPHABET) for _ in range(NEW_PASSWORD_LENGTH))


def with_new_password(template, values, password):
    """Aus Vorlage und Klartext-Werten eine Sicherungsdatei bauen, verschlüsselt mit ``password``."""
    key_material = secrets.token_bytes(16) + bytes(16)
    return _fill(template, values, key_material[:16] + bytes(16), password, key_material).encode("latin-1")


def store_decrypted(path, password):
    """Angekommene Datei ``path`` entschlüsselt ablegen (lesbar, Vorlage, Werte); das Original verschwindet."""
    with open(path, "rb") as f:
        data = f.read()
    readable, template, values = decrypt(data, password)
    for target, content in ((path + TEMPLATE_SUFFIX, template),
                            (path + VALUES_SUFFIX, json.dumps(values, ensure_ascii=False, indent=1))):
        with open(target, "w", encoding="latin-1" if target.endswith(TEMPLATE_SUFFIX) else "utf-8") as f:
            f.write(content)
        os.chmod(target, 0o600)
    with open(path, "w", encoding="latin-1") as f:
        f.write(readable)
    return len(values)


def load_decrypted(directory, name):
    """Vorlage und Werte einer entschlüsselt abgelegten Sicherungsdatei (oder None)."""
    template_path = os.path.join(directory, name + TEMPLATE_SUFFIX)
    if not os.path.isfile(template_path):
        return None
    with open(template_path, encoding="latin-1") as f:
        template = f.read()
    with open(os.path.join(directory, name + VALUES_SUFFIX), encoding="utf-8") as f:
        return template, json.load(f)
