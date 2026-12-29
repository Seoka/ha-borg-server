# SPDX-License-Identifier: GPL-3.0-or-later
"""Signal-Backups: entschlüsseln, bitgleich zurückbauen, Schlüssel wechseln, lesbar ausgeben (nur erzeugte Testdaten)."""

import gzip
import hashlib
import os
import time
import zipfile

import pytest
from borgsrv import core, downloads, repo, sources, store, util
from borgsrv.sources.syncthing import (
    inbox,
    messengerkeys,
    protowire,
    signalbackup,
    signalexport,
    syncthing,
)

KEY = "ab12" * 16
OTHER_KEY = "zz99" * 16
BACKUP_ID = bytes(range(16))
IV = bytes(range(50, 66))
MEDIA_KEY = bytes(range(64))
PHOTO = b"\xff\xd8 kein echtes Bild"
SNAPSHOT = "SignalBackups/signal-backup-2026-12-29-02-20-00"


def _varint(value):
    out = bytearray()
    while value >= 0x80:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes(out) + bytes([value])


def _msg(*pairs):
    out = b""
    for number, value in pairs:
        if isinstance(value, int):
            out += _varint(number << 3) + _varint(value)
        else:
            value = value.encode() if isinstance(value, str) else value
            out += _varint(number << 3 | 2) + _varint(len(value)) + value
    return out


def _pointer(content, name, kind, key=MEDIA_KEY):
    return _msg((4, kind), (7, name), (13, _msg((3, len(content)), (9, key), (10, hashlib.sha256(content).digest()))))


def _item(author, *content, mine=False, at=1_767_000_000_000):
    return _msg((4, _msg((1, 7), (2, author), (3, at), (9 if mine else 8, b""), *content)))


def _frames():
    standard = _msg((2, _msg((1, "Hallo <Welt>"))), (3, _msg((1, _pointer(PHOTO, "foto.jpg", "image/jpeg")))),
                    (6, _msg((1, "👍"), (2, 1))))
    missing = _msg((3, _msg((1, _pointer(b"weg", "weg.pdf", "application/pdf")))))
    return [
        _msg((1, 1), (2, 1_767_000_000_000)),
        _msg((1, b"")),
        _msg((2, _msg((1, 1), (5, b"")))),
        _msg((2, _msg((1, 2), (2, _msg((4, 49170), (11, "Erika"), (12, "Muster")))))),
        _msg((2, _msg((1, 3), (3, _msg((5, _msg((2, _msg((1, "Familie/Test")))))))))),
        _msg((2, _msg((1, 4), (6, b"")))),
        _msg((3, _msg((1, 7), (2, 2)))),
        _msg((3, _msg((1, 8), (2, 3)))),
        _item(2, (11, standard)),
        _item(1, (11, missing), mine=True),
        *(_item(2, (number, content)) for number, content in (
            (12, b""), (13, _msg((1, _msg((4, "😀"))))), (14, b""), (15, b""), (16, b""), (18, b""),
            (19, _msg((2, "❤"))), (20, _msg((1, "Pizza?"), (3, _msg((1, "Ja"), (2, b""))))))),
    ]


def _main(plain, key=KEY, padding=b"\0" * 300):
    path = "/tmp/signal-klartext"
    with open(path, "wb") as f:
        f.write(gzip.compress(plain) + padding)
    return b"".join(signalbackup._encrypted_chunks(path, IV, *signalbackup._message_keys(key, BACKUP_ID)))


def _metadata(key=KEY):
    return signalbackup._metadata_for(key, _msg((1, 1), (2, _msg((1, b"n" * 12), (2, b"i" * 16)))), BACKUP_ID)


def _media(content):
    path = "/tmp/signal-klartext"
    with open(path, "wb") as f:
        f.write(content + bytes(200))
    return b"".join(signalbackup._encrypted_chunks(path, IV, MEDIA_KEY[:32], MEDIA_KEY[32:]))


def _backup():
    plain = b"".join(_varint(len(f)) + f for f in _frames())
    name = hashlib.sha256(hashlib.sha256(PHOTO).digest() + MEDIA_KEY).hexdigest()
    return {f"{SNAPSHOT}/main": _main(plain), f"{SNAPSHOT}/metadata": _metadata(), f"{SNAPSHOT}/files": b"liste",
            f"SignalBackups/files/{name[:2]}/{name}": _media(PHOTO)}


def _write(root, files):
    for rel, data in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
    return str(root)


def _read(*parts):
    with open(os.path.join(*parts), "rb") as f:
        return f.read()


def test_key_derivation_matches_an_independent_value():
    aes_key, mac_key = signalbackup._message_keys(KEY, BACKUP_ID)
    assert (mac_key + aes_key).hex() == "4abe87779e5ca4bb5a829a741485291de3faf8b06888a8556ca641591086113a7b424d2320dc583b8c196540c45351642688b427f1eb17bc6534fe994849ccf6"
    metadata = bytes.fromhex("080112200a0c0707070707070707070707071210859a4f4d97fbec2b5aab095b9f68963d")
    assert signalbackup._backup_id(KEY, metadata) == BACKUP_ID


def _decrypted(tmp_path):
    root = _write(tmp_path, _backup())
    snapshot = os.path.join(root, SNAPSHOT)
    signalbackup.decrypt(snapshot, os.path.join(snapshot, "main"), [OTHER_KEY, KEY])
    os.unlink(os.path.join(snapshot, "main"))
    return root, snapshot


def test_decrypt_and_rebuild_the_very_same_files(tmp_path):
    root, snapshot = _decrypted(tmp_path)
    assert gzip.decompress(_read(snapshot, "main.gz")[:-300]).startswith(_varint(len(_frames()[0])))
    signalbackup.rebuild(snapshot, [OTHER_KEY, KEY])
    before = _backup()
    assert _read(snapshot, "main") == before[f"{SNAPSHOT}/main"]
    assert sorted(os.listdir(snapshot)) == ["files", "main", "metadata"]
    assert signalbackup.decrypted_snapshots(root) == []


def test_rebuild_with_a_foreign_key_fails_but_the_key_can_be_changed(tmp_path):
    _, snapshot = _decrypted(tmp_path)
    plain = _read(snapshot, "main.gz")
    with pytest.raises(signalbackup.SignalError, match="Keiner"):
        signalbackup.rebuild(snapshot, [OTHER_KEY])
    assert not os.path.exists(os.path.join(snapshot, "main"))
    signalbackup.change_key(snapshot, OTHER_KEY)
    with pytest.raises(signalbackup.SignalError, match="passt nicht"):
        signalbackup.decrypt(snapshot, str(tmp_path / "x"), [KEY])
    signalbackup.decrypt(snapshot, str(tmp_path / "x"), [OTHER_KEY])
    assert _read(str(tmp_path / "x.gz")) == plain


def test_unusable_snapshots_leave_nothing_behind(tmp_path):
    main, metadata = _backup()[f"{SNAPSHOT}/main"], _metadata()
    not_gzip = b"".join(signalbackup._encrypted_chunks(__file__, IV, *signalbackup._message_keys(KEY, BACKUP_ID)))
    for i, (m, meta, message) in enumerate((
            (main[:-1] + bytes([main[-1] ^ 1]), metadata, "passt nicht"), (b"kurz", metadata, "passt nicht"),
            (main, b"\x07\x07", "Unbekanntes Format"), (main, b"", "Unbekanntes Format"),
            (not_gzip, metadata, "Unbekanntes Format"))):
        snapshot = _write(tmp_path / str(i), {"main": m, "metadata": meta})
        with pytest.raises(signalbackup.SignalError, match=message):
            signalbackup.decrypt(snapshot, os.path.join(snapshot, "main"), [KEY])
        assert sorted(os.listdir(snapshot)) == ["main", "metadata"]


def test_protobuf_reader():
    message = protowire.Message(_msg((1, 300), (2, "a"), (2, "b")) + b"\x1d" + bytes(4) + b"\x21" + bytes(8))
    assert message.number(1) == 300 and message.text(2) == "b" and 3 in message and 4 in message and 5 not in message
    assert message.number(9) == 0 and message.text(9) == "" and len(message.messages(9)) == 0
    for bad in (b"\x0a\x05a", b"\x0b"):
        with pytest.raises(ValueError):
            protowire.Message(bad)


def test_export_is_readable(tmp_path):
    _, snapshot = _decrypted(tmp_path)
    target = str(tmp_path / "lesbar")
    assert signalexport.export(snapshot, target) == 1
    index = _read(target, "index.html").decode()
    assert "Erika Muster" in index and "Erika_Muster" not in index.split("</a>")[0].rsplit(">", 1)[-1]
    page = _read(target, "Erika Muster-7.html").decode()
    for text in ("Hallo &lt;Welt&gt;", "👍 Ich", "Kontakt", "Gelöschte Nachricht", "Pizza?\n– Ja (1)", "Einmal ansehen",
                 "weg.pdf: nicht im Backup", "Andere Nachricht", "❤", 'class="m ich"'):
        assert text in page, text
    media = os.listdir(os.path.join(target, "Medien"))
    assert len(media) == 1 and media[0].endswith(".jpg") and _read(target, "Medien", media[0]) == PHOTO


def _download(name, fmt, key=""):
    repo.invalidate()
    archives = repo.archives(template=store.Store().settings()["archive_template"], clients=["handy"])
    d = downloads.start(name, fmt, key, archives)
    for _ in range(100):
        d = downloads.view(d["token"])
        if d["state"] != "läuft":
            break
        time.sleep(0.1)
    assert d["state"] == "bereit", d["message"]
    with zipfile.ZipFile(downloads.get(d["token"])["path"]) as z:
        return d, {n: z.read(n) for n in z.namelist() if not n.endswith("/")}


def test_archive_and_downloads(borg_repo, tmp_path):
    st = store.Store()
    c = core.Core(st)
    sources.Sources(c)
    st.upsert({"name": "handy", "kind": "sync"})
    messengerkeys.SIGNAL.add("handy", KEY.upper())
    original = _backup()
    root = _write(syncthing.inbox("handy"), {f"Backup/Signal/{k}": v for k, v in original.items()} | {"Backup/x.txt": b"x"})
    name, notes = inbox.create_archive(c, st.get("handy"), [{"path": os.path.join(root, "Backup"), "label": "B"}], util.now())
    assert notes == []
    listed = util.borg(["list", "--format", "{path}{NL}", f"{repo.REPO}::{name}"]).stdout.splitlines()
    here = f"Backup/Signal/{SNAPSHOT}"
    assert f"{here}/main.gz" in listed and f"{here}/main" not in listed and "Backup/x.txt" in listed
    assert _read(root, here, "main") == original[f"{SNAPSHOT}/main"], "Eingang bleibt unverändert"

    _, files = _download(name, "signal")
    assert files == {f"Backup/Signal/{k}": v for k, v in original.items()}, "bitgleich und nur Signal"
    d, files = _download(name, "signal-newkey")
    new = _write(tmp_path / "neu", files)
    signalbackup.decrypt(os.path.join(new, here), str(tmp_path / "n"), [d["secret"].replace(" ", "")])
    _, files = _download(name, "signal", OTHER_KEY)
    typed = _write(tmp_path / "eigen", files)
    signalbackup.decrypt(os.path.join(typed, here), str(tmp_path / "e"), [OTHER_KEY])
    _, files = _download(name, "signal-plain")
    assert "Signal/index.html" in files and any(n.startswith("Signal/Medien/") for n in files)


def test_key_as_signal_shows_it():
    assert messengerkeys.SIGNAL.normalized("AB#= " * 16) == "abo0" * 16
    with pytest.raises(core.ValidationError, match="64 Zeichen"):
        messengerkeys.SIGNAL.normalized("ab")
