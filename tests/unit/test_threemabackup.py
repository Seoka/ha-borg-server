# SPDX-License-Identifier: GPL-3.0-or-later
"""Threema-Daten-Backups: entschlüsseln, bitgleich zurückbauen, Passwort wechseln (nur erzeugte Testdaten).

``BACKUP`` ist mit zip4j 2.11.6 erzeugt, der Bibliothek, mit der auch Threema schreibt; Passwort und Threema-ID sind die
öffentlichen Testwerte aus threema-android (``IdentityBackupTest``).
"""

import base64
import io
import os
import struct
import subprocess
import time
import zipfile
from types import SimpleNamespace

import pytest
from borgsrv import core, downloads, repo, sources, store, util
from borgsrv.sources.syncthing import (
    aeszip,
    inbox,
    messengerkeys,
    syncthing,
    threemabackup,
    threemaid,
)

PASSWORD = "superS3cr3tpaZZword"
OTHER = "neues-Paßwörd"
IDENTITY = b"ABCD1234" + b"\xcc" * 32
OLD_EXPORT = "MXC5-DNNQ-TD67-FLG3-ERIL-XZTX-EZH7-XD4B-X2IF-HJZN-744J-BPZS-S7U7-WNKL-IVN2-J7RX-STEU-X6ZX-VYH5-IHMQ"
NEW_EXPORT = ("AEMW-DRSQ-XRIX-N2HH-J5KC-F7OC-VZQD-BXRI-QCR4-ZUHC-DSQM-3QMN-7M4B-WIEW-MI3V-LODW-XRWS-ZJ3M-DAW2-JJDP-"
              "TPDQ-JAXN-SVB3-AKQP-46PL-T2ZL")
BACKUP = base64.b64decode(
    "UEsDBDMACQhjAHBwnV0AAAAAAAAAAAAAAAAIAAsAc2V0dGluZ3MBmQcAAgBBRQMIAEBa/QAuVVJHOgBN/4MAdCNsw+y1/WQwuoBwtTOxsrZ2JP"
    "DPowlWLObMJO58hGhQSwcIAAAAAC4AAAASAAAAUEsDBDMACQhjAHBwnV0AAAAAAAAAAAAAAAAIAAsAaWRlbnRpdHkBmQcAAgBBRQMIAAp0EhDi"
    "JD+ONMOFsBV30tpEywtFE7ghpinyD0XbKciRCc69hnRW07yWUyCgpjAnaYSMyaJxZyX2lcSl5eIPev+0JYEPQyZXH4vPeMghFzzA2Y3XU5PkKZ"
    "fZEW5rc/a2GWLgoJrclXd9ux/oRQ/wbRJTmudmybY8ewN+isQL7Ys7y6m3RVBLBwgAAAAAhAAAAGMAAABQSwMEMwAJCGMAcHCdXQAAAAAAAAAA"
    "AAAAABQACwBtZXNzYWdlX0VDSE9FQ0hPLmNzdgGZBwACAEFFAwgAFmwQS3uYLPWGjsl25c8Q7sN1bNc/gpdAx0+5wmS+Ix6yvm8XS/1LLEDyU1"
    "sjazvTpiUQ2ssArH+eXjAow+q0UYiLDFHtnC0V81BLBwgAAAAASQAAAAoCAABQSwMEMwAJCGMAcHCdXQAAAAAAAAAAAAAAAA8ACwBtZXNzYWdl"
    "X21lZGlhXzEBmQcAAgBBRQMIAOTTww0ZtPijN46DqjYCVxGh5aMVxbEqLWJM8pMhZojZeqBdFs9aPg0njFQf6Nw62jFmvvDUElBLBwgAAAAANg"
    "AAABUAAABQSwMEMwAJCGMAcHCdXQAAAAAAAAAAAAAAAAoACwBub25jZXMuY3N2AZkHAAIAQUUDCAAfPZ7L8qSSdftDe1TndeJoZm6rPdHTSfAr"
    "Zg+LSlJQSwcIAAAAAB4AAAAAAAAAUEsBAjMDMwAJCGMAcHCdXQAAAAAuAAAAEgAAAAgACwAAAAAAAAAAAKSBAAAAAHNldHRpbmdzAZkHAAIAQU"
    "UDCABQSwECMwMzAAkIYwBwcJ1dAAAAAIQAAABjAAAACAALAAAAAAAAAAAApIFvAAAAaWRlbnRpdHkBmQcAAgBBRQMIAFBLAQIzAzMACQhjAHBw"
    "nV0AAAAASQAAAAoCAAAUAAsAAAAAAAAAAACkgTQBAABtZXNzYWdlX0VDSE9FQ0hPLmNzdgGZBwACAEFFAwgAUEsBAjMDMwAJCGMAcHCdXQAAAA"
    "A2AAAAFQAAAA8ACwAAAAAAAAAAAKSBygEAAG1lc3NhZ2VfbWVkaWFfMQGZBwACAEFFAwgAUEsBAjMDMwAJCGMAcHCdXQAAAAAeAAAAAAAAAAoA"
    "CwAAAAAAAAAAAKSBSAIAAG5vbmNlcy5jc3YBmQcAAgBBRQMIAFBLBQYAAAAABQAFAFoBAACpAgAAAAA="
)
NAMES = ["settings", "identity", "message_ECHOECHO.csv", "message_media_1", "nonces.csv"]


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return str(path)


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def _decrypted(tmp_path):
    base = str(tmp_path / "b")
    threemabackup.decrypt(_write(base + ".zip", BACKUP), base, ["falsch123", PASSWORD])
    os.unlink(base + ".zip")
    return base


def test_identity_exports_of_threema():
    assert threemaid.decrypt(OLD_EXPORT, PASSWORD) == IDENTITY
    assert threemaid.decrypt(NEW_EXPORT, PASSWORD) == IDENTITY
    again = threemaid.encrypt(IDENTITY, OTHER)
    assert len(again) == len(OLD_EXPORT) and threemaid.decrypt(again, OTHER) == IDENTITY
    for text, password in ((OLD_EXPORT, "falsch"), (NEW_EXPORT, "falsch"), ("ABCD-EFGH", PASSWORD), ("1", PASSWORD)):
        with pytest.raises(ValueError):
            threemaid.decrypt(text, password)


def test_decrypt_and_rebuild_the_very_same_file(tmp_path):
    base = _decrypted(tmp_path)
    with zipfile.ZipFile(base + ".lesbar.zip") as z:
        assert z.testzip() is None and z.namelist() == NAMES
        assert z.read("message_ECHOECHO.csv").decode().count("Hallo Grüße") == 20
        assert z.read("identity").decode() == OLD_EXPORT, "geheimer Schlüssel bleibt verschlüsselt"
    with pytest.raises(threemabackup.ThreemaError, match="Keines"):
        threemabackup.rebuild(base, [OTHER])
    threemabackup.rebuild(base, [OTHER, PASSWORD])
    assert _read(base + ".zip") == BACKUP
    assert os.listdir(tmp_path) == ["b.zip"]


def test_change_password_reads_with_7z(tmp_path):
    base = _decrypted(tmp_path)
    with pytest.raises(threemabackup.ThreemaError, match="Threema-ID"):
        threemabackup.change_password(base, OTHER, [OTHER])
    threemabackup.change_password(base, "neues-Passwort", [OTHER, PASSWORD])
    r = subprocess.run([util.SEVENZIP, "t", "-pneues-Passwort", base + ".zip"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    threemabackup.decrypt(base + ".zip", str(tmp_path / "n"), ["neues-Passwort"])
    with zipfile.ZipFile(tmp_path / "n.lesbar.zip") as z:
        assert z.namelist() == NAMES
        assert threemaid.decrypt(z.read("identity").decode(), "neues-Passwort") == IDENTITY


def _plain_zip():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("settings", "x")
    return out.getvalue()


def _with_foreign_identity(tmp_path):
    base = _decrypted(tmp_path / "vorlage")
    with zipfile.ZipFile(base + ".lesbar.zip") as z, open(base + ".neu", "wb") as out:
        writer = aeszip.Writer(out, PASSWORD)
        data = threemaid.encrypt(IDENTITY, OTHER).encode()
        writer.add(z.getinfo("identity"), 0, len(data), len(data), aeszip.checked(iter([data]), 0, len(data)))
        writer.close()
    return _read(base + ".neu")


def test_unusable_files_leave_nothing_behind(tmp_path):
    broken = bytearray(BACKUP)
    broken[BACKUP.index(b"message_ECHOECHO.csv") + 80] ^= 1
    for i, (data, password, message) in enumerate((
            (BACKUP, OTHER, "passt nicht"), (bytes(broken), PASSWORD, "passt nicht"), (BACKUP[:500], PASSWORD, "Unbekanntes"),
            (_plain_zip(), PASSWORD, "Unbekanntes"), (_with_foreign_identity(tmp_path), PASSWORD, "Threema-ID"))):
        base = str(tmp_path / str(i) / "b")
        _write(base + ".zip", data)
        with pytest.raises(threemabackup.ThreemaError, match=message):
            threemabackup.decrypt(base + ".zip", base, [password])
        assert os.listdir(os.path.dirname(base)) == ["b.zip"]


def test_directory_entries_beyond_4_gib():
    out = io.BytesIO()
    writer = aeszip.Writer(out)
    info = zipfile.ZipInfo("gross")
    large = 5 * 2**30
    entry = writer._directory_entry(info, 0, large, large, 1, large)
    assert struct.pack("<HH3Q", 1, 24, large, large, large) in entry
    assert struct.pack("<HHQQ", 1, 16, large, large) in writer._header(info, 0, large, large, 1)
    writer.directory = [(zipfile.ZipInfo(str(n)), 0, 0, 0, 0, 0) for n in range(70_000)]
    writer.close()
    with zipfile.ZipFile(out) as z:
        assert len(z.namelist()) == 70_000


def test_foreign_zip_entries_are_refused():
    with pytest.raises(ValueError, match="aes extra"):
        aeszip._aes_extra(b"\x01\x00\x02\x00ab")
    for chunks, size, crc in (([b"ab"], 3, None), ([b"ab"], 2, 1)):
        with pytest.raises(ValueError, match="content"):
            list(aeszip.checked(chunks, 0, size, crc))
    entry = aeszip.Entry(SimpleNamespace(), 0, 0, 0, 5)
    with pytest.raises(ValueError, match="truncated"):
        list(aeszip.raw(io.BytesIO(b"abc"), entry))


def _download(name, fmt, key=""):
    repo.invalidate()
    archives = repo.archives(template=store.Store().settings()["archive_template"], clients=["handy"])
    d = downloads.start(name, fmt, key, archives)
    for _ in range(100):
        d = downloads.view(d["token"])
        if d["state"] != "läuft":
            break
        time.sleep(0.1)
    if d["state"] != "bereit":
        return d, None
    with zipfile.ZipFile(downloads.get(d["token"])["path"]) as z:
        return d, {n: z.read(n) for n in z.namelist() if not n.endswith("/")}


def test_archive_and_downloads(borg_repo, tmp_path):
    st = store.Store()
    c = core.Core(st)
    sources.Sources(c)
    st.upsert({"name": "handy", "kind": "sync"})
    messengerkeys.THREEMA.add("handy", PASSWORD)
    here = "Backup/Threema/threema-backup_1767000000000_1"
    root = syncthing.inbox("handy")
    _write(os.path.join(root, here + ".zip"), BACKUP)
    _write(os.path.join(root, "Backup/Threema/INCOMPLETE-threema-backup_2_1.zip"), b"halb")
    _write(os.path.join(root, "Backup/Threema/threema-backup_3_1.zip"), b"kaputt")
    name, notes = inbox.create_archive(c, st.get("handy"), [{"path": os.path.join(root, "Backup"), "label": "B"}], util.now())
    assert len(notes) == 1 and notes[0].startswith("threema-backup_3_1.zip: Unbekanntes")
    listed = util.borg(["list", "--format", "{path}{NL}", f"{repo.REPO}::{name}"]).stdout.splitlines()
    assert here + ".lesbar.zip" in listed and here + ".zip" not in listed
    assert "Backup/Threema/threema-backup_3_1.zip" in listed
    assert _read(os.path.join(root, here + ".zip")) == BACKUP, "Eingang bleibt unverändert"

    _, files = _download(name, "threema")
    assert files == {here + ".zip": BACKUP}, "bitgleich und nur Threema"
    d, files = _download(name, "threema-newkey")
    threemabackup.decrypt(_write(str(tmp_path / "neu.zip"), files[here + ".zip"]), str(tmp_path / "neu"), [d["secret"]])
    _, files = _download(name, "threema", OTHER)
    threemabackup.decrypt(_write(str(tmp_path / "eigen.zip"), files[here + ".zip"]), str(tmp_path / "eigen"), [OTHER])
    _, files = _download(name, "threema-plain")
    assert sorted(files) == sorted(f"{here}/{n}" for n in NAMES)
    messengerkeys.THREEMA.remove("handy")
    d, _ = _download(name, "threema-newkey")
    assert d["state"] == "fehler" and "Threema-ID" in d["message"]


def test_nothing_to_download(borg_repo):
    st = store.Store()
    c = core.Core(st)
    sources.Sources(c)
    st.upsert({"name": "handy", "kind": "sync"})
    root = syncthing.inbox("handy")
    _write(os.path.join(root, "Backup/threema-backup_1_1.zip"), BACKUP)
    name, _ = inbox.create_archive(c, st.get("handy"), [{"path": os.path.join(root, "Backup"), "label": "B"}], util.now())
    for fmt in ("threema-newkey", "threema-plain"):
        d, _ = _download(name, fmt)
        assert d["state"] == "fehler" and "kein entschlüsseltes Threema" in d["message"]


def test_password_is_kept_as_typed():
    assert messengerkeys.THREEMA.normalized(" Mit Leerzeichen \n") == " Mit Leerzeichen "
    with pytest.raises(core.ValidationError, match="6 Zeichen"):
        messengerkeys.THREEMA.normalized("kurz")
