# SPDX-License-Identifier: GPL-3.0-or-later
"""HA-Backup-Speicherort: Upload in den Puffer, Übernahme ins Repo, Rückbau, Löschen, HTTP-API."""

import base64
import http.client
import io
import json
import os
import tarfile
import threading
from http.server import ThreadingHTTPServer

import pytest
from borgsrv import naming, repo, transfer, util
from borgsrv.sources.homeassistant import haagent, haapi, hatar

MiB = 1024 * 1024


def make_ha_backup(backup_id, encrypted=False):
    """HA-Backup wie von Home Assistant: äußeres tar mit backup.json und inneren tar.gz."""
    def inner(files, dot=True):
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w:gz") as t:
            if dot:
                d = tarfile.TarInfo(".")
                d.type = tarfile.DIRTYPE
                t.addfile(d)
            for n, data in files.items():
                ti = tarfile.TarInfo(("./" if dot else "") + n)
                ti.size = len(data)
                t.addfile(ti, io.BytesIO(data))
            link = tarfile.TarInfo(("./" if dot else "") + "link")
            link.type = tarfile.LNKTYPE
            link.linkname = ("./" if dot else "") + next(iter(files))
            t.addfile(link)
        return raw.getvalue()

    entries = {
        "backup.json": json.dumps({"slug": backup_id}).encode(),
        "homeassistant.tar.gz": b"VERSCHLUESSELT" * 100 if encrypted else inner({"configuration.yaml": b"a: 1\n",
                                                                                 "big.bin": os.urandom(300000)}),
        "core_mosquitto.tar.gz": inner({"data/x": b"mq"}, dot=False),
        "plain.tar": b"kein tar wirklich",
    }
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as t:
        d = tarfile.TarInfo("ordner")
        d.type = tarfile.DIRTYPE
        t.addfile(d)
        for n, data in entries.items():
            ti = tarfile.TarInfo(n)
            ti.size = len(data)
            ti.mtime = 1700000000
            t.addfile(ti, io.BytesIO(data))
        sym = tarfile.TarInfo("symlink")
        sym.type = tarfile.SYMTYPE
        sym.linkname = "backup.json"
        t.addfile(sym)
    return raw.getvalue(), entries


def members(blob):
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:") as t:
        out = {}
        for m in t:
            if m.isfile():
                data = t.extractfile(m).read()
                if m.name.endswith(".tar.gz"):
                    try:
                        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as it:
                            data = {x.name: it.extractfile(x).read() if x.isfile() else x.type for x in it}
                    except tarfile.TarError:
                        pass
                out[m.name] = data
            elif m.isdir():
                out[m.name] = "dir"
        return out


@pytest.fixture
def agent(borg_repo, monkeypatch):
    monkeypatch.setattr(transfer, "TEST_SIZE", 32 * MiB)
    monkeypatch.setattr(transfer, "EXTENT", 4 * MiB)
    transfer.prepare()
    changes = []
    haagent.configure(lambda: naming.DEFAULT_TEMPLATE, lambda: changes.append(1), lambda: ["seoka"])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), haapi.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], changes
    srv.shutdown()
    srv.server_close()


def call(port, method, path, body=None, headers=None, token=True, chunked=False):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {haapi.token()}"
    if chunked:
        h["Transfer-Encoding"] = "chunked"
        c.putrequest(method, path)
        for k, v in h.items():
            c.putheader(k, v)
        c.endheaders()
        for i in range(0, len(body), 70000):
            part = body[i:i + 70000]
            c.send(b"%x;ext=1\r\n" % len(part) + part + b"\r\n")
        c.send(b"0\r\nX-Trailer: 1\r\n\r\n")
    else:
        c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    try:
        return r.status, json.loads(data)
    except ValueError:
        return r.status, data


def upload(port, bid, blob, chunked=False, meta=None):
    meta = meta or {"backup_id": bid, "name": f"Backup {bid}", "date": "2026-11-30T03:00:00+01:00",
                    "size": len(blob)}
    h = {"X-Backup-Metadata": base64.b64encode(json.dumps(meta).encode()).decode()}
    return call(port, "PUT", f"/api/ha/backups/{bid}", blob, h, chunked=chunked)


def test_full_cycle(agent):
    port, changes = agent
    blob, entries = make_ha_backup("abc123")
    assert upload(port, "abc123", blob) == (200, {"ok": True, "bytes": len(blob)})
    assert haagent.status()["pending"] == 1
    st, body = call(port, "GET", "/api/ha/backups")
    assert st == 200 and [b["backup_id"] for b in body["backups"]] == ["abc123"]
    st, still_buffered = call(port, "GET", "/api/ha/backups/abc123/download")
    assert st == 200 and still_buffered == blob
    assert haagent._process_queue({}) is True
    items = repo.archives(force=True, template=naming.DEFAULT_TEMPLATE, clients=["seoka"])
    (a,) = items
    assert a["client"] == "homeassistant" and a["name"].startswith("homeassistant-2026-11-30-03-00")
    info = hatar.decode_comment(a["comment"])
    assert info["meta"]["name"] == "Backup abc123"
    kinds = {e["name"]: e["kind"] for e in info["layout"]}
    assert kinds == {"ordner": "dir", "backup.json": "file", "homeassistant.tar.gz": "tar",
                     "core_mosquitto.tar.gz": "tar", "plain.tar": "file"}
    st, rebuilt_from_repo = call(port, "GET", "/api/ha/backups/abc123/download")
    assert st == 200
    assert members(rebuilt_from_repo) == members(blob)
    assert call(port, "GET", "/api/ha/backups/abc123")[1]["name"] == "Backup abc123"
    s = haagent.status()
    assert s["backups"] == 1 and s["pending"] == 0 and s["last_backup"].startswith("2026-11-30")
    assert upload(port, "abc123", blob, chunked=True)[0] == 200
    assert haagent._deletions() == [a["name"]], "neue Fassung ersetzt die alte"
    haagent._process_queue({})
    assert len(repo.archives(force=True)) == 1
    assert call(port, "DELETE", "/api/ha/backups/abc123") == (200, {"ok": True})
    assert call(port, "GET", "/api/ha/backups")[1] == {"backups": []}
    assert call(port, "DELETE", "/api/ha/backups/abc123")[0] == 404, "schon ausgeblendet"
    haagent._process_queue({})
    assert len(repo.archives(force=True)) == 1, "HA darf nicht löschen, nur ausblenden"
    assert upload(port, "abc123", blob)[0] == 200
    assert [b["backup_id"] for b in call(port, "GET", "/api/ha/backups")[1]["backups"]] == ["abc123"], \
        "erneut hochgeladen ist es wieder sichtbar"
    assert changes


def test_encrypted_backup_is_kept_raw(agent):
    port, _ = agent
    blob, _ = make_ha_backup("enc1", encrypted=True)
    assert upload(port, "enc1", blob)[0] == 200
    haagent._process_queue({})
    (a,) = repo.archives(force=True, template=naming.DEFAULT_TEMPLATE)
    kinds = {e["name"]: e.get("path") for e in hatar.decode_comment(a["comment"])["layout"]}
    assert kinds["homeassistant.tar.gz"] == "_raw/homeassistant.tar.gz"
    dest = os.path.join(repo.workdir("tmp"), "out.tar")
    haagent.rebuild("enc1", dest)
    assert members(open(dest, "rb").read()) == members(blob)


def test_errors(agent, monkeypatch):
    port, _ = agent
    assert call(port, "GET", "/api/ha/info", token=False)[0] == 401
    st, info = call(port, "GET", "/api/ha/info")
    assert st == 200 and info["ok"] is True and info["free"] > 0
    assert call(port, "GET", "/api/ha/nix")[0] == 404
    assert call(port, "GET", "/nix")[0] == 404
    assert call(port, "GET", "/api/ha/backups/fehlt")[0] == 404
    assert call(port, "GET", "/api/ha/backups/b%20d")[0] == 400
    assert call(port, "DELETE", "/api/ha/backups/fehlt")[0] == 404
    assert call(port, "GET", "/api/ha/backups/fehlt/download")[0] == 404
    without_metadata = call(port, "PUT", "/api/ha/backups/x1", b"x")
    assert without_metadata[0] == 400
    assert call(port, "PUT", "/api/ha/backups/x1", b"x", {"X-Backup-Metadata": "!!"})[0] == 400
    assert upload(port, "x1", b"x", meta={"backup_id": "anders"})[0] == 400
    content_length_longer_than_body = "100"
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    c.putrequest("PUT", "/api/ha/backups/x2")
    for k, v in {"Authorization": f"Bearer {haapi.token()}", "Content-Length": content_length_longer_than_body,
                 "X-Backup-Metadata": base64.b64encode(b'{"backup_id": "x2"}').decode()}.items():
        c.putheader(k, v)
    c.endheaders()
    c.send(b"nur wenig")
    c.sock.shutdown(1)
    assert c.getresponse().status == 500
    assert haagent.status()["pending"] == 0
    monkeypatch.setattr(haagent, "list_backups", lambda: 1 / 0)
    assert call(port, "GET", "/api/ha/backups")[0] == 500
    monkeypatch.setattr(util, "TEST_MODE", False)
    assert call(port, "GET", "/api/ha/info")[0] == 403, "127.0.0.1 ist nicht das HA-Netz"
    monkeypatch.setitem(haapi._lan, "allowed", lambda: True)
    assert call(port, "GET", "/api/ha/info")[0] != 403


def test_upload_rejections(agent, monkeypatch):
    def chunks(*parts):
        return lambda: iter(parts)
    with pytest.raises(haagent.AgentError, match="Unvollständig"):
        haagent.upload("u1", {}, chunks(b"ab"), 5)
    monkeypatch.setattr(haagent.buffer.BlobWriter, "write", lambda self, d: (_ for _ in ()).throw(haagent.buffer.BufferFull()))
    with pytest.raises(haagent.AgentError, match="Puffer voll"):
        haagent.upload("u1", {}, chunks(b"ab"), 2)
    monkeypatch.setattr(haagent.buffer.BlobWriter, "write", lambda self, d: (_ for _ in ()).throw(OSError("platt")))
    with pytest.raises(haagent.AgentError, match="abgebrochen"):
        haagent.upload("u1", {}, chunks(b"ab"), 2)
    assert haagent.receiving() == []
    with pytest.raises(haagent.AgentError):
        haagent.check_id("../x")


def test_legacy_spool_and_failures(agent, monkeypatch):
    """Bis 0.4.x lagen Uploads als Datei in ha-spool; die werden weiter übernommen."""
    blob, _ = make_ha_backup("old1")
    with open(haagent._spool("old1", "tar"), "wb") as f:
        f.write(blob)
    util.write_json(haagent._spool("old1", "json"), {"meta": {"backup_id": "old1", "date": "2026-01-01T00:00:00"}})
    assert "old1" in haagent._spooled()
    src = haagent._Source("old1")
    assert src.size == len(blob) and src.open().read(5) == blob[:5]
    with pytest.raises(haagent.AgentError):
        haagent._Source("fehlt")
    failed = {}
    monkeypatch.setattr(haagent, "_import", lambda bid, client: 1 / 0)
    haagent._process_queue(failed)
    assert ("homeassistant", "old1") in failed
    failed_before_retry = dict(failed)
    haagent._process_queue(failed)
    assert failed == failed_before_retry, "gesperrtes Backup wird nicht sofort erneut versucht"
    monkeypatch.undo()
    monkeypatch.setattr(util, "is_mounted", lambda: True)
    haagent._process_queue({})
    assert not os.path.exists(haagent._spool("old1", "tar"))
    assert len(repo.archives(force=True)) == 1
    haagent.delete_backup("old1")
    assert haagent.list_backups() == [] and len(repo.archives(force=True)) == 1


def test_import_failure_cleans_up(agent, monkeypatch):
    port, _ = agent
    upload(port, "bad1", b"kein tar" * 1000)
    failed = {}
    haagent._process_queue(failed)
    assert ("homeassistant", "bad1") in failed and repo.archives(force=True) == []
    blob, _ = make_ha_backup("bad2")
    upload(port, "bad2", blob)
    def fail_midway_through_import(*a):
        raise ZeroDivisionError
    monkeypatch.setattr(hatar, "flatten", fail_midway_through_import)
    haagent._process_queue(failed)
    assert ("homeassistant", "bad2") in failed and repo.archives(force=True) == []


def test_wait_while_client_writes_directly(agent, monkeypatch):
    states = iter([True, True, False])
    monkeypatch.setattr(haagent.repo, "direct_writer_active", lambda: next(states))
    monkeypatch.setattr(haagent.time, "sleep", lambda s: None)
    haagent._busy["importing"] = {"waiting": False}
    haagent._wait_while_client_writes_directly()
    assert haagent._busy["importing"]["waiting"] is False and haagent._busy["importing"]["since"]
    haagent._busy["importing"] = None
    util.write_json(os.path.join(repo.SESSIONS, "c.1.json"), {"client": "c", "pid": os.getpid(), "state": "sichert",
                                                              "mode": "direkt"})
    monkeypatch.undo()
    monkeypatch.setattr(util, "is_mounted", lambda: True)
    assert repo.direct_writer_active() is True


def test_status_and_announce(agent, monkeypatch):
    monkeypatch.setattr(haapi.supervisor, "self_info", lambda: {})
    haapi.announce()
    posted = []
    monkeypatch.setattr(haapi.supervisor, "self_info", lambda: {"hostname": "abc-borg"})
    monkeypatch.setattr(haapi.supervisor, "api", lambda path, **kw: posted.append(kw["body"]) or {})
    haapi.announce()
    assert posted[0]["config"]["host"] == "abc-borg" and posted[0]["config"]["token"] == haapi.token()
    monkeypatch.setattr(haagent, "_all_archived", lambda: (_ for _ in ()).throw(repo.RepoError("x")))
    assert haagent.status() == {"enabled": True, "error": "x", "per_client": {}}
    monkeypatch.setattr(util, "is_mounted", lambda: False)
    assert haagent.status()["backups"] == 0
    with pytest.raises(haagent.AgentError):
        haagent.list_backups()
    assert hatar.decode_comment("ha1:!!!") is None and hatar.decode_comment(None) is None


def test_address_allowed(monkeypatch):
    monkeypatch.setitem(haapi._lan, "allowed", lambda: False)
    assert haapi.address_allowed("172.30.32.1") and not haapi.address_allowed("192.168.178.97")
    monkeypatch.setitem(haapi._lan, "allowed", lambda: True)
    assert haapi.address_allowed("192.168.178.97")
    haapi.configure(lambda: False)
    assert haapi._lan["allowed"]() is False and haapi._clients["remember"]("pi", "10.0.0.1") is False


def test_client_address_modes(agent, monkeypatch):
    port, _ = agent
    remembered = []
    monkeypatch.setattr(util, "TEST_MODE", False)
    monkeypatch.setitem(haapi._lan, "allowed", lambda: True)
    monkeypatch.setitem(haapi._clients, "remember", lambda name, addr: remembered.append((name, addr)) or True)
    pi = {"name": "pi", "allowed_mode": "detected"}
    monkeypatch.setitem(haapi._clients, "for_token", lambda t: pi if t == "pi-token" else None)
    assert as_pi(port, "GET", "/api/ha/info")[0] == 200 and remembered == [("pi", "127.0.0.1")]
    pi["allowed_from"] = "10.0.0.1"
    assert as_pi(port, "GET", "/api/ha/info")[0] == 403, "erkannte Adresse gilt danach fest"
    pi.update(allowed_mode="range", allowed_from="127.0.0.0/8")
    assert as_pi(port, "GET", "/api/ha/info")[0] == 200 and len(remembered) == 1


def upload_as(port, token, bid, blob):
    meta = {"backup_id": bid, "name": f"Backup {bid}", "date": "2026-12-01T03:00:00+01:00", "size": len(blob)}
    h = {"X-Backup-Metadata": base64.b64encode(json.dumps(meta).encode()).decode(), "Authorization": f"Bearer {token}"}
    return call(port, "PUT", f"/api/ha/backups/{bid}", blob, h, token=False)


@pytest.fixture
def second_ha(agent, monkeypatch):
    port, _ = agent
    haagent.configure(lambda: naming.DEFAULT_TEMPLATE, lambda: None, lambda: ["seoka", "homeassistant", "pi"],
                      lambda: ["homeassistant", "pi"])
    monkeypatch.setitem(haapi._clients, "for_token", lambda t: {"name": "pi"} if t == "pi-token" else None)
    yield port
    haagent.configure(lambda: naming.DEFAULT_TEMPLATE, lambda: None, lambda: ["seoka"])


def as_pi(port, method, path):
    return call(port, method, path, headers={"Authorization": "Bearer pi-token"}, token=False)


def test_each_ha_client_sees_and_hides_only_its_own_backups(second_ha):
    port = second_ha
    own_blob, _ = make_ha_backup("haus1")
    pi_blob, _ = make_ha_backup("pi1")
    assert upload(port, "haus1", own_blob)[0] == 200
    assert upload_as(port, "pi-token", "pi1", pi_blob)[0] == 200
    assert upload_as(port, "falsch", "pi2", pi_blob)[0] == 401
    assert as_pi(port, "GET", "/api/ha/info")[1]["client"] == "pi"
    pending = haagent.status()["per_client"]
    assert pending["pi"]["pending"] == 1 and pending["homeassistant"]["pending"] == 1

    haagent._process_queue({})
    repo.invalidate()
    clients = {a["client"]: a["name"] for a in haagent._archives()}
    assert set(clients) == {"homeassistant", "pi"}, "jedes HA sichert unter seinem eigenen Clientnamen"
    assert clients["pi"].startswith("pi-")

    assert [b["backup_id"] for b in as_pi(port, "GET", "/api/ha/backups")[1]["backups"]] == ["pi1"]
    assert [b["backup_id"] for b in call(port, "GET", "/api/ha/backups")[1]["backups"]] == ["haus1"]
    assert as_pi(port, "GET", "/api/ha/backups/haus1")[0] == 404, "fremde Backups sind unsichtbar"
    assert as_pi(port, "DELETE", "/api/ha/backups/haus1")[0] == 404, "fremde Backups lassen sich nicht löschen"
    assert call(port, "DELETE", "/api/ha/backups/pi1")[0] == 404
    st, rebuilt = as_pi(port, "GET", "/api/ha/backups/pi1/download")
    assert st == 200 and members(rebuilt) == members(pi_blob)
    assert haagent.is_ha_client("pi") and not haagent.is_ha_client("seoka")

    assert as_pi(port, "DELETE", "/api/ha/backups/pi1")[0] == 200
    assert as_pi(port, "GET", "/api/ha/backups")[1] == {"backups": []}
    assert [b["backup_id"] for b in call(port, "GET", "/api/ha/backups")[1]["backups"]] == ["haus1"]
    haagent._process_queue({})
    repo.invalidate()
    assert {a["client"] for a in haagent._archives()} == {"homeassistant", "pi"}, "bleibt bis zur Aufbewahrung"


def test_ha_client_address_rule():
    assert haapi._in_networks("192.168.1.20", "10.0.0.0/8, 192.168.1.20")
    assert not haapi._in_networks("192.168.1.21", "10.0.0.0/8,192.168.1.20")
