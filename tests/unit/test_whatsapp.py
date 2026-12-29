# SPDX-License-Identifier: GPL-3.0-or-later
"""WhatsApp-Backups: ent- und verschlüsseln, Schlüssel im Tresor, Archiv und Downloads (nur erzeugte Testdaten)."""

import hashlib
import json
import os
import re
import sqlite3
import time
import zipfile
import zlib

import pytest
from borgsrv import core, downloads, repo, sources, store, util, vault
from borgsrv.sources.syncthing import inbox, messengerkeys, syncthing, whatsapp
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY = bytes(range(32)).hex()
OTHER_KEY = bytes(range(100, 132)).hex()
IV = b"0123456789abcdef"
INFO = b"\x0a\x092.26.12.1\x12\x0200"


def _header(flag=True, iv=IV):
    proto = b"\x08\x01" + b"\x1a" + bytes([len(iv) + 2]) + b"\x0a" + bytes([len(iv)]) + iv
    proto += b"\x22" + bytes([len(INFO)]) + INFO
    return bytes([len(proto)]) + (b"\x01" if flag else b"") + proto


def _crypt15(content, key=KEY, flag=True, compress=True, md5=True):
    header = _header(flag)
    sealed = AESGCM(whatsapp._aes_key(key)).encrypt(IV, zlib.compress(content, 1) if compress else content, None)
    data = header + sealed
    return data + hashlib.md5(data).digest() if md5 else data


def _database(tmp_path, text="Hallo"):
    path = tmp_path / "quelle.db"
    path.unlink(missing_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("create table message (text)")
        db.executemany("insert into message values (?)", [(f"{text} {i}",) for i in range(500)])
    db.close()
    return path.read_bytes()


def test_key_derivation_matches_an_independent_value():
    assert whatsapp._aes_key(bytes(32).hex()).hex() == "000cd53075979ccd61531727d933d4c1aa747ff468f65b8bdf89ffa174e7e757"


@pytest.mark.parametrize("flag,compress,md5", [(True, True, True), (False, False, False), (False, True, False)])
def test_decrypt_and_encrypt_again(tmp_path, flag, compress, md5):
    content = _database(tmp_path)
    source, plain = tmp_path / "a.db.crypt15", str(tmp_path / "a.db")
    source.write_bytes(_crypt15(content, flag=flag, compress=compress, md5=md5))
    whatsapp.decrypt(str(source), plain, [OTHER_KEY, KEY])
    assert open(plain, "rb").read() == content
    assert os.stat(plain).st_mtime_ns == source.stat().st_mtime_ns
    info = json.load(open(plain + whatsapp.HEADER_SUFFIX))
    assert info == {"kopf": _header(flag).hex(), "gepackt": compress, "md5": md5}

    again = tmp_path / "neu.crypt15"
    whatsapp.encrypt(plain, str(again), OTHER_KEY)
    data, header = again.read_bytes(), _header(flag)
    at = header.index(IV)
    iv = data[at:at + 16]
    assert data[:len(header)] == header.replace(IV, iv) and iv != IV, "gleicher Kopf, neuer IV"
    body = data[len(header):-16] if md5 else data[len(header):]
    opened = AESGCM(whatsapp._aes_key(OTHER_KEY)).decrypt(iv, body, None)
    assert (zlib.decompress(opened) if compress else opened) == content
    assert not md5 or hashlib.md5(data[:-16]).digest() == data[-16:]


def test_large_files_are_handled_in_pieces(tmp_path, monkeypatch):
    monkeypatch.setattr(whatsapp, "CHUNK", 1000)
    content = os.urandom(12_345)
    source, plain = tmp_path / "g.crypt15", str(tmp_path / "g")
    source.write_bytes(_crypt15(content))
    whatsapp.decrypt(str(source), plain, [KEY])
    assert open(plain, "rb").read() == content


def _damaged(data):
    middle = len(data) // 2
    return data[:middle] + bytes([data[middle] ^ 1]) + data[middle + 1:]


@pytest.mark.parametrize("data,message", [
    (_crypt15(b"x" * 5000, key=OTHER_KEY), "passt nicht"),
    (_damaged(_crypt15(os.urandom(5000))), "passt nicht"),
    (_crypt15(b"x" * 5000, compress=False)[:-40], "passt nicht"),
    (b"", "abgeschnitten"),
    (_header(), "abgeschnitten"),
    (b"SQLite format 3\0" + bytes(200), "Unbekanntes Format"),
    (_header(iv=b"kurz") + bytes(200), "Unbekanntes Format"),
])
def test_unusable_files_leave_nothing_behind(tmp_path, data, message):
    source, plain = tmp_path / "a.crypt15", tmp_path / "a"
    source.write_bytes(data)
    with pytest.raises(whatsapp.WhatsAppError, match=message):
        whatsapp.decrypt(str(source), str(plain), [KEY])
    assert os.listdir(tmp_path) == ["a.crypt15"]


def test_truncated_zlib_is_reported(tmp_path):
    packed = zlib.compress(b"y" * 5000)[:-3]
    source = tmp_path / "a.crypt15"
    source.write_bytes(_header() + AESGCM(whatsapp._aes_key(KEY)).encrypt(IV, packed, None))
    with pytest.raises(whatsapp.WhatsAppError, match="unvollständig"):
        whatsapp.decrypt(str(source), str(tmp_path / "a"), [KEY])


def _app():
    st = store.Store()
    c = core.Core(st)
    return st, c, sources.Sources(c).get("sync")


class _Request:
    def __init__(self, name, body=None):
        self.params, self.body = (name, "whatsapp"), body or {}


def _call(source, method, name, body=None):
    route = next(r for r in source.routes() if r.method == method and "messenger" in r.pattern)
    return route.handler(_Request(name, body))


def test_keys_are_kept_in_the_vault_and_never_shown(caplog):
    st, _, source = _app()
    st.upsert({"name": "handy", "kind": "sync"})
    spaced = " ".join(re.findall("....", KEY.upper()))
    _call(source, "POST", "handy", {"key": spaced})
    _call(source, "POST", "handy", {"key": OTHER_KEY})
    assert messengerkeys.WHATSAPP.keys("handy") == [OTHER_KEY, KEY]
    view = store.public_view(st.get("handy"))
    assert view["messengers"]["whatsapp"]["set"] and view["messengers"]["whatsapp"]["older"] == 1
    for public in (json.dumps(view), json.dumps(vault.status()), caplog.text, open(vault.DB_FILE, "rb").read().hex()):
        assert KEY not in public and OTHER_KEY not in public
    for bad in (" ", "12", KEY[:-1] + "g"):
        with pytest.raises(core.ValidationError, match="64 Zeichen"):
            _call(source, "POST", "handy", {"key": bad})
    _call(source, "DELETE", "handy")
    assert messengerkeys.WHATSAPP.status("handy") == {"set": False, "since": None, "older": 0}
    messengerkeys.WHATSAPP.add("handy", KEY)
    st.delete("handy")
    assert messengerkeys.WHATSAPP.keys("handy") == []
    with pytest.raises(core.ApiError):
        _call(source, "POST", "homeassistant", {"key": KEY})


def _fill_inbox(files):
    root = syncthing.inbox("handy")
    for rel, data in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
    return root


def _paths(name):
    r = util.borg(["list", "--format", "{type} {path}{NL}", f"{repo.REPO}::{name}"])
    assert r.returncode == 0, r.stderr
    return sorted(line[2:] for line in r.stdout.splitlines() if line.startswith("- "))


def _download(name, fmt, key=""):
    repo.invalidate()
    archives = repo.archives(template=store.Store().settings()["archive_template"], clients=["handy"])
    d = downloads.start(name, fmt, key, archives)
    for _ in range(100):
        if downloads.view(d["token"])["state"] != "läuft":
            break
        time.sleep(0.1)
    d = downloads.view(d["token"])
    if d["state"] != "bereit":
        return d, {}
    with zipfile.ZipFile(downloads.get(d["token"])["path"]) as z:
        return d, {n: z.read(n) for n in z.namelist() if not n.endswith("/")}


def _opened(data, key, tmp_path):
    source, plain = tmp_path / "geladen.crypt15", tmp_path / "geladen"
    source.write_bytes(data)
    whatsapp.decrypt(str(source), str(plain), [key])
    return plain.read_bytes()


def test_archive_holds_readable_chats_and_offers_three_downloads(borg_repo, tmp_path):
    st, c, _ = _app()
    st.upsert({"name": "handy", "kind": "sync"})
    messengerkeys.WHATSAPP.add("handy", KEY)
    content = _database(tmp_path)
    chats, broken = _crypt15(content), _crypt15(content, key=OTHER_KEY)
    root = _fill_inbox({
        "WhatsApp Ordner/Databases/msgstore.db.crypt15": chats,
        "WhatsApp Ordner/Databases/msgstore-2026-12-01.1.db.crypt15": broken,
        "WhatsApp Ordner/Backups/[wa]*.db.crypt15": _crypt15(b"PK\3\4rest", compress=False, md5=False),
        "WhatsApp Ordner/Media/bild.jpg": b"bild",
        "WhatsApp Ordner/.stversions/alt.crypt15": chats,
        "Kamera/foto.jpg": b"foto"})
    folders = [{"path": os.path.join(root, d), "label": d} for d in ("Kamera", "WhatsApp Ordner")]
    name, notes = inbox.create_archive(c, st.get("handy"), folders, util.now())
    assert len(notes) == 1 and notes[0].startswith("msgstore-2026-12-01.1.db.crypt15: ")
    assert _paths(name) == sorted([
        "Kamera/foto.jpg", "WhatsApp Ordner/Media/bild.jpg",
        "WhatsApp Ordner/Backups/[wa]*.db", "WhatsApp Ordner/Backups/[wa]*.db.crypt15-kopf.json",
        "WhatsApp Ordner/Databases/msgstore.db", "WhatsApp Ordner/Databases/msgstore.db.crypt15-kopf.json",
        "WhatsApp Ordner/Databases/msgstore-2026-12-01.1.db.crypt15"])
    assert open(os.path.join(root, "WhatsApp Ordner/Databases/msgstore.db.crypt15"), "rb").read() == chats
    assert os.listdir(c.work_dir(inbox.STAGING)) == [], "kein Klartext bleibt im Arbeitsordner"

    db = "WhatsApp Ordner/Databases/msgstore.db"
    d, files = _download(name, "whatsapp")
    assert d["secret"] is None and _opened(files[db + ".crypt15"], KEY, tmp_path) == content
    assert db not in files and not any(n.endswith("kopf.json") for n in files)
    d, files = _download(name, "whatsapp-newkey")
    assert _opened(files[db + ".crypt15"], d["secret"].replace(" ", ""), tmp_path) == content
    d, files = _download(name, "whatsapp-plain")
    assert files[db] == content and d["secret"] is None and not any(n.endswith("kopf.json") for n in files)
    messengerkeys.WHATSAPP.remove("handy")
    d, _ = _download(name, "whatsapp")
    assert d["state"] == "fehler" and "kein Schlüssel hinterlegt" in d["message"]
    _, files = _download(name, "whatsapp", OTHER_KEY)
    assert _opened(files[db + ".crypt15"], OTHER_KEY, tmp_path) == content


def test_without_key_or_beside_a_plain_file_nothing_is_replaced(borg_repo):
    st, c, _ = _app()
    st.upsert({"name": "handy", "kind": "sync"})
    root = _fill_inbox({"W/a.db.crypt15": _crypt15(b"x"), "W/a.db": b"schon da"})
    folders = [{"path": os.path.join(root, "W"), "label": "W"}]
    name, notes = inbox.create_archive(c, st.get("handy"), folders, util.now())
    assert notes == [] and _paths(name) == ["W/a.db", "W/a.db.crypt15"]
    d, _ = _download(name, "whatsapp-plain")
    assert d["state"] == "fehler" and "kein entschlüsseltes" in d["message"]
    messengerkeys.WHATSAPP.add("handy", KEY)
    decrypted, replaced, notes = whatsapp.decrypt_inbox("handy", root, ["W"], c.work_dir(inbox.STAGING), [KEY])
    assert decrypted == replaced == [] and "Daneben" in notes[0]


def test_overview_reports_backups_that_stay_encrypted(borg_repo):
    st, c, source = _app()
    client = st.upsert({"name": "handy", "kind": "sync"})
    messengerkeys.WHATSAPP.add("handy", KEY)
    root = _fill_inbox({"W/a.db.crypt15": _crypt15(b"x", key=OTHER_KEY)})
    view = {"folders": [{"id": "w", "label": "W", "path": os.path.join(root, "W"), "sequence": 1}]}
    source.inbox._archive(client, view, "Test")
    assert "passt nicht" in source.view()["decrypt_notes"]["handy"][0] and source.view()["last"]["handy"]
    messengerkeys.WHATSAPP.add("handy", OTHER_KEY)
    source.inbox._archive(client, view, "Test")
    assert source.view()["decrypt_notes"]["handy"] == []


def test_switch_keeps_backups_encrypted_even_with_a_key(borg_repo):
    st, c, source = _app()
    st.upsert({"name": "handy", "kind": "sync"})
    _call(source, "POST", "handy", {"key": KEY, "decrypt": False})
    root = _fill_inbox({"W/a.db.crypt15": _crypt15(b"x")})
    folders = [{"path": os.path.join(root, "W"), "label": "W"}]
    name, notes = inbox.create_archive(c, st.get("handy"), folders, util.now())
    assert notes == [] and _paths(name) == ["W/a.db.crypt15"]
    st.upsert({"name": "handy", "title": "Neu"}, original_name="handy")
    assert store.public_view(st.get("handy"))["messengers"]["whatsapp"]["decrypt"] is False, "Speichern behält den Schalter"
    _call(source, "POST", "handy", {"decrypt": True})
    assert messengerkeys.active_keys(st.get("handy"), "whatsapp") == [KEY]
