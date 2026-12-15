# SPDX-License-Identifier: GPL-3.0-or-later
"""Verschlüsselte HA-Backups: Schlüssel je HA-Client, Entschlüsseln beim Übernehmen, Wiederverschlüsseln beim Rückbau."""

import copy
import io
import json
import os
import stat
import tarfile
import time

import pytest
from borgsrv import (
    downloads,
    haagent,
    hacrypt,
    hakeys,
    hatar,
    identity,
    naming,
    repo,
    store,
    util,
    vault,
)
from securetar import SecureTarArchive
from test_haagent import agent, call, make_ha_backup, members, upload  # noqa: F401

KEY = "AB12-CD34-EF56-GH78-IJ90-KL12-MN34"
OTHER_KEY = "ZZ99-YY88-XX77-WW66-VV55-UU44-TT33"


def encrypt_like_home_assistant(plain_blob, password, version=3):
    """Wie Home Assistant (backup/util.py ``_encrypt_backup``): innere tars einzeln verschlüsselt, backup.json lesbar."""
    out = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(plain_blob), mode="r:") as source, \
            SecureTarArchive(fileobj=out, mode="w", password=password, create_version=version) as target:
        for member in source:
            data = source.extractfile(member) if member.isfile() else None
            if member.name == "backup.json":
                meta = json.loads(data.read())
                meta["protected"] = True
                raw = json.dumps(meta).encode()
                info = copy.copy(member)
                info.size = len(raw)
                target.tar.addfile(info, io.BytesIO(raw))
            elif member.name.endswith(".tar.gz"):
                target.import_tar(data, member)
            else:
                target.tar.addfile(member, data)
    return out.getvalue()


def decrypt_like_home_assistant(blob, password):
    """Wie Home Assistant beim Wiederherstellen: jedes innere tar mit dem Passwort öffnen."""
    out = {}
    with SecureTarArchive(fileobj=io.BytesIO(blob), mode="r", password=password) as archive:
        for member in archive.tar:
            if member.name.endswith(".tar.gz") and hacrypt.version_of(archive.tar.extractfile(member)):
                with archive.extract_tar(member) as decrypted, \
                        tarfile.open(fileobj=decrypted, mode="r|gz") as inner:
                    out[member.name] = {x.name: inner.extractfile(x).read() if x.isfile() else x.type
                                        for x in inner}
            elif member.isfile():
                out[member.name] = archive.tar.extractfile(member).read()
            elif member.isdir():
                out[member.name] = "dir"
    return out


def plain_members(blob):
    found = members(blob)
    found["backup.json"] = json.loads(found["backup.json"])
    return found


def archive_of(backup_id):
    for a in repo.archives(force=True, template=naming.DEFAULT_TEMPLATE, clients=["seoka"]):
        info = hatar.decode_comment(a["comment"])
        if info["meta"]["backup_id"] == backup_id:
            return a, info
    raise AssertionError(backup_id)


def rebuilt(backup_id, client=haagent.CLIENT):
    dest = os.path.join(repo.workdir("tmp"), f"{backup_id}.tar")
    haagent.rebuild(backup_id, dest, client)
    with open(dest, "rb") as f:
        return f.read()


def archive_stats(archive_name):
    r = util.borg(["info", "--json", f"{repo.REPO}::{archive_name}"])
    return json.loads(r.stdout)["archives"][0]["stats"]


@pytest.mark.parametrize("version", [2, 3])
def test_encrypted_backup_is_stored_decrypted_and_rebuilt_encrypted(agent, version):  # noqa: F811
    port, _ = agent
    plain, _ = make_ha_backup("sec1")
    blob = encrypt_like_home_assistant(plain, KEY, version)
    hakeys.add(haagent.CLIENT, KEY)
    assert upload(port, "sec1", blob)[0] == 200
    assert haagent._process_queue({}) is True
    a, info = archive_of("sec1")
    layout = {e["name"]: e for e in info["layout"]}
    assert layout["homeassistant.tar.gz"]["kind"] == "tar"
    assert layout["homeassistant.tar.gz"]["secure"] == {"version": version, "key": hakeys.fingerprint(KEY)}
    assert layout["core_mosquitto.tar.gz"]["secure"]["version"] == version
    assert KEY not in a["comment"] and KEY not in json.dumps(info)
    listed = util.borg(["list", "--format", "{path}{NL}", f"{repo.REPO}::{a['name']}"]).stdout.split()
    assert "homeassistant/configuration.yaml" in listed and "core_mosquitto/data/x" in listed
    assert haagent.status()["per_client"][haagent.CLIENT]["stored_encrypted"] == 0
    restored = rebuilt("sec1")
    assert decrypt_like_home_assistant(restored, KEY) == decrypt_like_home_assistant(blob, KEY)
    assert decrypt_like_home_assistant(restored, KEY)["homeassistant.tar.gz"] == members(plain)["homeassistant.tar.gz"]
    with SecureTarArchive(fileobj=io.BytesIO(restored), mode="r", password=KEY) as archive:
        inner = archive.tar.getmember("homeassistant.tar.gz")
        assert hacrypt.version_of(archive.tar.extractfile(inner)) == version
        assert archive.validate(inner)
    st, downloaded = call(port, "GET", "/api/ha/backups/sec1/download")
    assert st == 200 and decrypt_like_home_assistant(downloaded, KEY) == decrypt_like_home_assistant(blob, KEY)


def _download(archive, fmt):
    it = downloads.start(archive["name"], fmt, "", [archive])
    for _ in range(600):
        if it["state"] != "läuft":
            break
        time.sleep(0.05)
        it = downloads.view(it["token"])
    return {**it, **downloads._items[it["token"]]}


def test_download_with_new_key_restores_with_new_key_only(agent):  # noqa: F811
    port, _ = agent
    plain, _ = make_ha_backup("nk1")
    blob = encrypt_like_home_assistant(plain, KEY)
    hakeys.add(haagent.CLIENT, KEY)
    assert upload(port, "nk1", blob)[0] == 200
    haagent._process_queue({})
    a, _ = archive_of("nk1")
    it = _download(a, "ha-newkey")
    assert it["state"] == "bereit", it.get("message")
    new = downloads.view(it["token"])["secret"]
    assert it["filename"].endswith("-neuer-schluessel.tar") and new != KEY
    assert len(new) == 34 and new.count("-") == 6
    with open(it["path"], "rb") as f:
        restored = f.read()
    assert decrypt_like_home_assistant(restored, new) == decrypt_like_home_assistant(blob, KEY)
    with pytest.raises((hacrypt.InvalidPasswordError, hacrypt.SecureTarError)):
        decrypt_like_home_assistant(restored, KEY)
    assert hakeys.keys(haagent.CLIENT) == [KEY], "der neue Schlüssel wird nirgends gespeichert"
    assert new not in json.dumps(vault.read_json(hacrypt.hakeys.KEYS_SECRET, {}))
    downloads.cleanup()


def test_download_with_new_key_needs_a_decrypted_encrypted_backup(agent):  # noqa: F811
    port, _ = agent
    assert upload(port, "nk2", make_ha_backup("nk2")[0])[0] == 200
    haagent._process_queue({})
    a, _ = archive_of("nk2")
    with pytest.raises(downloads.DownloadError, match="unverschlüsselt an"):
        downloads.start(a["name"], "ha-newkey", "", [a])
    assert upload(port, "nk3", encrypt_like_home_assistant(make_ha_backup("nk3")[0], KEY))[0] == 200
    haagent._process_queue({})
    a, _ = archive_of("nk3")
    with pytest.raises(downloads.DownloadError, match="noch verschlüsselt"):
        downloads.start(a["name"], "ha-newkey", "", [a])


def test_second_encrypted_backup_deduplicates(agent):  # noqa: F811
    port, _ = agent
    plain, _ = make_ha_backup("dd1")
    hakeys.add(haagent.CLIENT, KEY)
    first = encrypt_like_home_assistant(plain, KEY)
    second = encrypt_like_home_assistant(plain.replace(b'"dd1"', b'"dd2"'), KEY)
    assert first[2048:] != second[2048:], "jede Verschlüsselung sieht anders aus"
    assert upload(port, "dd1", first)[0] == 200
    haagent._process_queue({})
    assert upload(port, "dd2", second)[0] == 200
    haagent._process_queue({})
    stats = archive_stats(archive_of("dd2")[0]["name"])
    assert stats["deduplicated_size"] < 30000 < 300000 < stats["original_size"]


def test_without_matching_key_the_backup_is_kept_unchanged(agent):  # noqa: F811
    port, _ = agent
    plain, _ = make_ha_backup("raw1")
    blob = encrypt_like_home_assistant(plain, KEY)
    hakeys.add(haagent.CLIENT, OTHER_KEY)
    assert upload(port, "raw1", blob)[0] == 200
    haagent._process_queue({})
    _, info = archive_of("raw1")
    entry = {e["name"]: e for e in info["layout"]}["homeassistant.tar.gz"]
    assert entry == {**entry, "kind": "file", "path": "_raw/homeassistant.tar.gz", "encrypted": True}
    assert haagent.status()["per_client"][haagent.CLIENT]["stored_encrypted"] == 1
    assert members(rebuilt("raw1")) == members(blob)


def test_without_any_key_the_backup_is_kept_unchanged(agent, caplog):  # noqa: F811
    port, _ = agent
    blob = encrypt_like_home_assistant(make_ha_backup("raw2")[0], KEY, 2)
    assert upload(port, "raw2", blob)[0] == 200
    haagent._process_queue({})
    assert "kein Schlüssel hinterlegt" in caplog.text and KEY not in caplog.text
    assert decrypt_like_home_assistant(rebuilt("raw2"), KEY) == decrypt_like_home_assistant(blob, KEY)


def test_older_key_stays_for_older_backups_and_removing_blocks_rebuild(agent):  # noqa: F811
    port, _ = agent
    hakeys.add(haagent.CLIENT, KEY)
    blob = encrypt_like_home_assistant(make_ha_backup("old1")[0], KEY)
    assert upload(port, "old1", blob)[0] == 200
    haagent._process_queue({})
    hakeys.add(haagent.CLIENT, OTHER_KEY)
    assert hakeys.status(haagent.CLIENT)["older"] == 1
    assert decrypt_like_home_assistant(rebuilt("old1"), KEY) == decrypt_like_home_assistant(blob, KEY)
    hakeys.remove(haagent.CLIENT)
    with pytest.raises(haagent.AgentError) as e:
        rebuilt("old1")
    assert e.value.status == 409 and "nicht mehr hinterlegt" in str(e.value)
    assert call(port, "GET", "/api/ha/backups/old1/download")[0] == 409
    hakeys.add(haagent.CLIENT, KEY)
    assert decrypt_like_home_assistant(rebuilt("old1"), KEY) == decrypt_like_home_assistant(blob, KEY)


def test_keys_belong_to_their_client(agent):  # noqa: F811
    hakeys.add("zweites-ha", KEY)
    assert hakeys.keys("zweites-ha") == [KEY] and hakeys.keys(haagent.CLIENT) == []
    assert not hacrypt.keyring_for(haagent.CLIENT) and hacrypt.keyring_for("zweites-ha")


def test_rebuild_into_without_keyring_refuses_encrypted_entries():
    layout = [{"name": "homeassistant.tar.gz", "kind": "tar", "dir": "homeassistant", "gzip": True, "dot": False,
               "mode": 0o644, "mtime": 0, "uid": 0, "gid": 0, "uname": "", "gname": "",
               "secure": {"version": 3, "key": "0" * 16}}]
    exported = io.BytesIO()
    with tarfile.open(fileobj=exported, mode="w"):
        pass
    exported.seek(0)
    with tarfile.open(fileobj=exported, mode="r|") as src, \
            tarfile.open(fileobj=io.BytesIO(), mode="w") as out, pytest.raises(hacrypt.MissingKey):
        hatar.rebuild_into(layout, src, out, os.path.join(util.DATA_DIR, "inner"))
    assert hatar.key_fingerprints(layout) == {"0" * 16}


def test_version_of_recognises_only_securetar_headers():
    assert hacrypt.version_of(io.BytesIO(b"SecureTar\x03" + b"\0" * 6)) == 3
    assert hacrypt.version_of(io.BytesIO(b"SecureTar\x02" + b"\0" * 6)) == 2
    assert hacrypt.version_of(io.BytesIO(b"SecureTar\x07" + b"\0" * 6)) is None
    assert hacrypt.version_of(io.BytesIO(b"\x1f\x8b\x08 kein SecureTar")) is None
    assert hacrypt.version_of(io.BytesIO(b"kurz")) is None


def test_keyring_rejects_unsupported_version_and_unknown_key():
    ring = hacrypt.KeyRing([KEY])
    legacy_header = b"SecureTar\x01" + b"\0" * 6 + b"\0" * 16
    assert ring.find(lambda: io.BytesIO(legacy_header), len(legacy_header)) is None
    with pytest.raises(hacrypt.MissingKey):
        ring.encrypted("unbekannt", 3, io.BytesIO(b""), 0)


def test_key_store(mounted):
    assert hakeys.status("ha2") == {"set": False, "since": None, "older": 0}
    for bad in ("", "   ", "x" * 300, "mit\nZeilenumbruch"):
        with pytest.raises(store.ValidationError):
            hakeys.add("ha2", bad)
    hakeys.add("ha2", f"  {KEY} ")
    hakeys.add("ha2", OTHER_KEY)
    hakeys.add("ha2", KEY)
    assert hakeys.keys("ha2") == [KEY, OTHER_KEY]
    status = hakeys.status("ha2")
    assert status["set"] is True and status["older"] == 1 and status["since"]
    assert not os.path.exists(os.path.join(util.DATA_DIR, "ha_backup_keys.json")), "nur im Tresor"
    assert KEY.encode() in vault.read(hakeys.KEYS_SECRET)
    with open(vault.DB_FILE, "rb") as f:
        assert KEY.encode() not in f.read()
    mirrored = os.path.join(identity.disk_dir(), "keys.kdbx")
    assert stat.S_IMODE(os.stat(mirrored).st_mode) == 0o600
    assert hakeys.remove("ha2") == {"set": False, "since": None, "older": 0}
    assert hakeys.remove("ha2")["set"] is False
    assert hakeys.fingerprint(KEY) != hakeys.fingerprint(OTHER_KEY) and KEY not in hakeys.fingerprint(KEY)
