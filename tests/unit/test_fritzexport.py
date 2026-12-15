# SPDX-License-Identifier: GPL-3.0-or-later
"""Sicherungsdateien der FRITZ!Box: entschlüsseln, bitgleich wieder verschlüsseln, mit neuem Kennwort ausgeben."""

import base64
import json
import os
import secrets

import pytest
from borgsrv.sources.fritzbox import fritzexport as fe

PASSWORD = "Sicherung!2026"
VALUES = ["wlan-schluessel-123", "", "C:\\pfad\\mit\\backslash", "ä" * 40, "x" * 15, "y" * 24]


def make_export(password=PASSWORD, values=VALUES, crlf=False):
    """Sicherungsdatei wie von der Fritzbox: Kopf mit Password=, verschlüsselte Werte in CFG- und B64-Abschnitten."""
    material = secrets.token_bytes(32)
    key = material[:16] + bytes(16)
    secret = [fe._encode(v.encode("latin-1") + b"\0", key) for v in values]
    lines = ["**** FRITZ!Box 7520 CONFIGURATION EXPORT",
             "Password=" + fe._encode(material, fe._bootstrap_key(password)),
             "FirmwareVersion=164.08.26",
             "CONFIG_INSTALL_TYPE=ipq40xx_4G",
             "**** CFGFILE:ar7.cfg",
             "ar7cfg {",
             f'        passphrase = "{secret[0]}";',
             f'        username = "{secret[1]}";',
             f'        path = "{secret[2]}";',
             '        plain = "C:\\\\echt";',
             "}",
             "",
             "**** END OF FILE ****",
             "**** CFGFILE:wlan.cfg",
             f'key = "{secret[3]}"; other = "{secret[4]}";',
             "**** END OF FILE ****",
             "**** B64FILE:phonebook.dat",
             base64.b64encode(b"\x00\x01binaer" * 20).decode(),
             "**** END OF FILE ****",
             "**** CFGFILE:last.cfg",
             f"pin = {secret[5]}",
             "**** END OF FILE ****",
             "**** END OF EXPORT 00000000 ****",
             ""]
    text = "\n".join(lines)
    if crlf:
        text = text.replace("\n", "\r\n")
    return fe._with_checksum(text).encode("latin-1")


def test_real_fritzbox_values_decode_and_reencode_bit_identical():
    """Testwerte echter Boxen aus dem Projekt fritzdecode (gitlab.com/xiretza/fritzdecode, AGPL-3.0)."""
    for plain, token, key in [
        (b"test", "5AEWFTDNEIXGOGVTKJYBXJ2JK1B1LDDUXDLOAQPSQTPGI6LCQRLP1E5DEPNJIF45F4ADNFTXZF31541T",
         "7695206a0422786fc612643ed2f337d9"),
        (b"testuser", "XLSJ6KVR2KNNBUVJHBA1NPMDEZCHZI4GAMY3BMNUJ5CN4PAGLKWD5K5M5GJYBXKBF1BJE5JX5GEFA4W5",
         "19d1c0f994c4a7157a99363d8d600975"),
    ]:
        k = bytes.fromhex(key) + bytes(16)
        iv, data, filler = fe._decode(token, k)
        assert data.rstrip(b"\0") == plain
        assert fe._encode(data, k, iv, filler) == fe.PREFIX + token
        fresh = fe._encode(data, k)
        assert fresh != fe.PREFIX + token and len(fresh) == len(fe.PREFIX + token)
        assert fe._decode(fresh[4:], k)[1] == data


@pytest.mark.parametrize("crlf", [False, True])
def test_decrypt_is_checked_bit_identical_and_readable(crlf):
    data = make_export(crlf=crlf)
    assert fe.is_export(data) and not fe.is_export(b"Subject: hallo\n")
    readable, template, values = fe.decrypt(data, PASSWORD)
    assert values == VALUES
    assert "wlan-schluessel-123" in readable and 'path = "C:\\\\pfad\\\\mit\\\\backslash"' in readable
    assert fe.SECRET_RE.search(readable.split("**** CFGFILE", 1)[1]) is None
    assert f"**** END OF EXPORT {fe.checksum(readable):08X} ****" in readable
    assert "$$$$#0#" in template and "wlan-schluessel" not in template


def test_new_password_gives_a_valid_file_that_opens_only_with_it():
    _, template, values = fe.decrypt(make_export(), PASSWORD)
    new = fe.new_password()
    assert len(new) == fe.NEW_PASSWORD_LENGTH and new != PASSWORD
    out = fe.with_new_password(template, values, new)
    assert fe.decrypt(out, new)[2] == VALUES
    with pytest.raises(fe.ExportError, match="Kennwort"):
        fe.decrypt(out, PASSWORD)
    assert fe.with_new_password(template, values, new) != out, "jedes Mal neue IVs und Füllbytes"


def test_wrong_password_bad_checksum_and_broken_files_are_errors():
    data = make_export()
    with pytest.raises(fe.ExportError, match="Kennwort"):
        fe.decrypt(data, "falsch")
    with pytest.raises(fe.ExportError, match="Prüfsumme"):
        fe.decrypt(data.replace(b"164.08.26", b"164.08.25"), PASSWORD)
    with pytest.raises(fe.ExportError, match="Keine Sicherungsdatei"):
        fe.decrypt(b"hallo\n", PASSWORD)
    no_password = fe._with_checksum(data.decode("latin-1").replace("Password=", "Kennwort=")).encode("latin-1")
    with pytest.raises(fe.ExportError, match="Password= fehlt"):
        fe.decrypt(no_password, PASSWORD)
    with pytest.raises(fe.ExportError, match="Ende"):
        fe.checksum(data.decode("latin-1").split("\n**** END OF EXPORT")[0])
    with pytest.raises(fe.ExportError, match="Unbekannter Abschnitt"):
        fe.checksum(data.decode("latin-1").replace("B64FILE", "XYZFILE"))
    with pytest.raises(fe.ExportError, match="zu kurz"):
        fe._decode("AAAA", bytes(32))


def test_bit_difference_keeps_the_file_encrypted(monkeypatch):
    data = make_export()
    real = fe._encode
    monkeypatch.setattr(fe, "_encode", lambda d, k, iv=None, filler=None: real(d, k, iv, None))
    with pytest.raises(fe.ExportError, match="nicht dieselbe Datei"):
        fe.decrypt(data, PASSWORD)


def test_store_and_load_decrypted(tmp_path):
    path = tmp_path / "FRITZ.Box 7520.export"
    path.write_bytes(make_export())
    assert fe.store_decrypted(str(path), PASSWORD) == len(VALUES)
    assert b"wlan-schluessel-123" in path.read_bytes()
    assert oct(os.stat(str(path) + fe.TEMPLATE_SUFFIX).st_mode & 0o777) == "0o600"
    assert json.loads((tmp_path / (path.name + fe.VALUES_SUFFIX)).read_text()) == VALUES
    template, values = fe.load_decrypted(str(tmp_path), path.name)
    assert fe.decrypt(fe.with_new_password(template, values, "neu"), "neu")[2] == VALUES
    assert fe.load_decrypted(str(tmp_path), "fehlt.export") is None
