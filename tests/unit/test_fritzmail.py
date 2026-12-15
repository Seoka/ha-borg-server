# SPDX-License-Identifier: GPL-3.0-or-later
"""Fritzbox-Briefkasten: SMTP-Empfang, Anmeldung, Lieferungen und Archive im Repo."""

import base64
import logging
import os
import smtplib
import threading
import time
from contextlib import contextmanager
from email.message import EmailMessage

import pytest
from borgsrv import (
    archivestatus,
    core,
    downloads,
    naming,
    repo,
    sources,
    store,
    util,
    vault,
)
from borgsrv.sources import ssh
from borgsrv.sources.fritzbox import fritzexport, fritzmail, passwords
from conftest import as_borg
from test_fritzexport import PASSWORD, VALUES, make_export

EXPORT = b"**** FRITZ!Box 7520 CONFIGURATION EXPORT\nPassword=$$$$ABC\n" * 50


@pytest.fixture
def mailbox(borg_repo):
    st = store.Store()
    changes = []

    @contextmanager
    def repo_turn():
        with repo.write_lock:
            yield

    box = fritzmail.Mailbox(core.Core(st, lambda: naming.DEFAULT_TEMPLATE, st.client_names,
                                      lambda: changes.append(1), repo_turn, threading.Lock()))
    box.changes = changes
    server = box.serve(port=0)
    box.port = server.server_address[1]
    yield box
    server.shutdown()
    server.server_close()


def _add(box, name="7520", **extra):
    client = box.core.store.upsert({"name": name, "kind": "fritzbox", **extra})
    return client["name"], _source(box.core.store, "fritzbox").new_mail_password(client["name"])


def _mail(subject="FRITZ!Box: Sicherung der Einstellungen", attachments=(("FRITZ.Box 7520.export", EXPORT),),
          text="Die Einstellungen Ihrer FRITZ!Box wurden gesichert."):
    m = EmailMessage()
    m["From"] = "fritzbox-7520@borg-server.lan"
    m["To"] = "fritzbox-7520@borg-server.lan"
    m["Subject"] = subject
    m["Date"] = "Tue, 15 Dec 2026 09:00:00 +0100"
    m.set_content(text)
    for name, data in attachments:
        m.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    return m


def _send(box, user, password, message, mechanism=None):
    with smtplib.SMTP("127.0.0.1", box.port, timeout=10) as smtp:
        smtp.ehlo()
        if mechanism:
            smtp.user, smtp.password = user, password
            smtp.auth(mechanism, getattr(smtp, "auth_" + mechanism.lower()), initial_response_ok=False)
        else:
            smtp.login(user, password)
        return smtp.send_message(message)


def _archives(name):
    found = repo.archives(force=True, template=naming.DEFAULT_TEMPLATE, clients=store.Store().client_names())
    return [a for a in found if a.get("client") == name]


def _files(archive):
    r = as_borg("borg", "list", "--format", "{path}{NL}", f"{repo.REPO}::{archive}", env={**os.environ, **util.borg_env()})
    assert r.returncode == 0, r.stderr
    return sorted(r.stdout.splitlines())


def _extract(archive, path, encoding="utf-8"):
    r = as_borg("borg", "extract", "--stdout", f"{repo.REPO}::{archive}", path, env={**os.environ, **util.borg_env()},
                encoding=encoding)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_store_validates_fritzbox_clients(mounted):
    st = store.Store()
    c = st.upsert({"name": "7520", "kind": "fritzbox", "title": "Fritzbox Flur", "public_key": "egal"})
    assert c["name"] == "fritzbox-7520" and c["kind"] == "fritzbox" and not ssh.is_ssh(c) and "public_key" not in c
    assert store.public_view(c)["has_password"] is False
    password = _source(st, "fritzbox").new_mail_password("fritzbox-7520")
    assert len(password) == passwords.MAIL_PASSWORD_LENGTH and not set("0O1lI") & set(password)
    saved = st.get("fritzbox-7520")
    assert saved["mail_password_hash"] == store.hash_token(password)
    view = store.public_view(saved)
    assert view["has_password"] is True and "mail_password_hash" not in view
    again = st.upsert({"title": "Neu", "mail_password_hash": "untergeschoben"}, original_name="fritzbox-7520")
    assert again["mail_password_hash"] == saved["mail_password_hash"], "Hash bleibt, nicht über die Oberfläche setzbar"
    with pytest.raises(store.ValidationError):
        _source(st, "fritzbox").new_mail_password("homeassistant")
    with pytest.raises(store.ValidationError, match="SSH"):
        ssh.replace_key(st, "fritzbox-7520", "ssh-ed25519 AAAA")
    with pytest.raises(store.ValidationError):
        st.upsert({"name": "x", "kind": "fritzbox", "allowed_mode": "detected"})


def test_attachment_names_are_safe():
    taken = set()
    assert fritzmail.safe_filename("../../etc/passwd", taken) == "passwd"
    assert fritzmail.safe_filename("C:\\Users\\box.export", taken) == "box.export"
    assert fritzmail.safe_filename("FRITZ!Box 7520 (UI).export", taken) == "FRITZ_Box 7520 (UI).export"
    assert fritzmail.safe_filename("", taken) == "anhang"
    assert fritzmail.safe_filename(".versteckt", taken) == "versteckt"
    assert fritzmail.safe_filename("mail.json", taken) == "mail-2.json"
    assert fritzmail.safe_filename("a.export", {"a.export", "a-2.export"}) == "a-3.export"
    assert fritzmail.safe_filename("ohne", {"ohne"}) == "ohne-2"


def test_parse_message():
    m = _mail(attachments=(("a.export", b"1"), ("a.export", b"2")))
    mail = fritzmail.parse_message(m.as_bytes())
    assert mail["subject"] == "FRITZ!Box: Sicherung der Einstellungen"
    assert mail["attachments"] == [("a.export", b"1"), ("a-2.export", b"2")]
    assert "gesichert" in mail["text"]


def test_backup_mail_becomes_an_archive(mailbox, caplog):
    caplog.set_level(logging.INFO, logger="borg")
    name, password = _add(mailbox)
    assert _send(mailbox, name, password, _mail()) == {}
    deliveries = fritzmail.pending_deliveries(name)
    assert len(deliveries) == 1, "erst auf der Platte, dann bestätigt"
    view = mailbox.view()["clients"][name]
    assert view["waiting"] == 1 and view["last_mail"]["attachments"] == ["FRITZ.Box 7520.export"]
    mailbox.tick()
    archives = _archives(name)
    assert len(archives) == 1 and fritzmail.pending_deliveries(name) == []
    archive = archives[0]["name"]
    assert _files(archive) == ["FRITZ.Box 7520.export", "mail.json", "mail.txt"]
    assert _extract(archive, "FRITZ.Box 7520.export").encode() == EXPORT
    assert '"subject": "FRITZ!Box: Sicherung der Einstellungen"' in _extract(archive, "mail.json")
    memory = util.read_json(fritzmail.state_file(), {})[name]
    assert memory["archive"] == archive and memory["error"] is None
    assert password not in caplog.text
    assert mailbox.view()["clients"][name]["waiting"] == 0


def test_login_mechanism_and_test_mail_without_attachment(mailbox):
    name, password = _add(mailbox)
    _send(mailbox, name, password, _mail(subject="Testmail", attachments=()), mechanism="LOGIN")
    _send(mailbox, name, password, _mail(subject="Testmail 2", attachments=()), mechanism="PLAIN")
    assert fritzmail.pending_deliveries(name) == []
    mailbox.tick()
    assert _archives(name) == []
    last = mailbox.view()["clients"][name]["last_mail"]
    assert last["subject"] == "Testmail 2" and last["attachments"] == []


def test_wrong_password_is_refused(mailbox, caplog):
    caplog.set_level(logging.INFO, logger="borg")
    name, password = _add(mailbox)
    with pytest.raises(smtplib.SMTPAuthenticationError):
        _send(mailbox, name, "falsch", _mail())
    with pytest.raises(smtplib.SMTPAuthenticationError):
        _send(mailbox, "homeassistant", password, _mail())
    with pytest.raises(smtplib.SMTPAuthenticationError):
        _send(mailbox, "fehlt", password, _mail())
    assert "abgelehnt" in caplog.text and "falsch" not in caplog.text
    with smtplib.SMTP("127.0.0.1", mailbox.port, timeout=10) as smtp:
        smtp.ehlo()
        code, _ = smtp.mail("x@y")
        assert code == 530, "ohne Anmeldung keine Mail"


def test_only_allowed_addresses(mailbox):
    name, password = _add(mailbox, allowed_mode="static", allowed_from="192.168.178.1")
    with pytest.raises(smtplib.SMTPAuthenticationError):
        _send(mailbox, name, password, _mail())
    client = mailbox.core.store.get(name)
    assert fritzmail.address_allowed(client, "192.168.178.1")
    assert not fritzmail.address_allowed(client, "192.168.178.2")
    assert not fritzmail.address_allowed({**client, "allowed_mode": "any"}, "8.8.8.8"), "nie aus dem Internet"
    assert fritzmail.address_allowed({**client, "allowed_mode": "any"}, "10.0.0.7")
    assert not fritzmail.address_allowed(client, "kaputt")


class FakeConnection:
    def __init__(self, lines):
        self.lines = [line.encode() + b"\r\n" for line in lines]
        self.replies = []

    def read_line(self):
        return self.lines.pop(0) if self.lines else None

    def reply(self, code, text):
        self.replies.append((code, text))


def _talk(mailbox, lines, peer="127.0.0.1"):
    conn = FakeConnection(lines)
    fritzmail.Session(mailbox, peer, conn.read_line, conn.reply).run()
    return conn.replies


def test_protocol_details(mailbox, monkeypatch):
    name, password = _add(mailbox)
    assert _talk(mailbox, ["EHLO x"], peer="8.8.8.8") == [(554, "Nur aus dem Heimnetz.")]
    plain = base64.b64encode(f"\0{name}\0{password}".encode()).decode()
    replies = _talk(mailbox, ["HELO x", "NOOP", "FOO", "123", "AUTH CRAM-MD5", f"AUTH PLAIN {plain}", f"AUTH PLAIN {plain}",
                              "RCPT TO:<a@b>", "DATA", "MAIL x", "MAIL FROM:<a@b> SIZE=999999999999",
                              "MAIL FROM:<a@b>", "RCPT x", "RSET", "QUIT"])
    assert [code for code, _ in replies] == [220, 250, 250, 502, 502, 504, 235, 503, 503, 503, 501, 552, 250, 501,
                                            250, 221]
    bad = base64.b64encode(b"nur-eins").decode()
    replies = _talk(mailbox, [f"AUTH PLAIN {bad}", "AUTH PLAIN !!!", "AUTH LOGIN", "*", "AUTH PLAIN", "x", "NOOP"])
    assert [code for code, _ in replies] == [220, 535, 535, 334, 501, 334, 535], "nach drei Fehlversuchen ist Schluss"
    monkeypatch.setattr(fritzmail, "MAX_RECIPIENTS", 1)
    login = [f"AUTH PLAIN {plain}", "MAIL FROM:<a@b>", "RCPT TO:<a@b>"]
    assert _talk(mailbox, [*login, "RCPT TO:<c@d>"])[-1][0] == 452
    monkeypatch.setattr(fritzmail, "MAX_MESSAGE_BYTES", 10)
    replies = _talk(mailbox, [*login, "DATA", "Subject: viel zu lang", "", "..text", ".", "QUIT"])
    assert [code for code, _ in replies[-3:]] == [354, 552, 221]
    with pytest.raises(ConnectionError):
        _talk(mailbox, [*login, "DATA", "Subject: abgebrochen"])


def test_delivery_needs_the_disk(mailbox, monkeypatch):
    name, password = _add(mailbox)
    monkeypatch.setattr(util, "is_mounted", lambda: False)
    with pytest.raises(smtplib.SMTPDataError) as e:
        _send(mailbox, name, password, _mail())
    assert e.value.smtp_code == 451
    assert mailbox.view()["clients"][name]["waiting"] == 0 and mailbox.errors() == {}
    mailbox.tick()


def test_unreadable_and_unsaved_mails(mailbox, monkeypatch):
    name, password = _add(mailbox)
    client = mailbox.core.store.get(name)
    monkeypatch.setattr(fritzmail, "parse_message", lambda raw: 1 / 0)
    with pytest.raises(fritzmail.Rejected) as e:
        mailbox.deliver(client, b"x")
    assert e.value.code == 554
    monkeypatch.undo()
    monkeypatch.setattr(util, "is_mounted", lambda: True)

    def disk_full(*args):
        raise OSError("Platte voll")
    monkeypatch.setattr(fritzmail, "save_delivery", disk_full)
    with pytest.raises(fritzmail.Rejected) as e:
        mailbox.deliver(client, _mail().as_bytes())
    assert e.value.code == 451


def test_half_written_delivery_is_not_archived(mailbox, monkeypatch):
    name, _ = _add(mailbox)
    mail = fritzmail.parse_message(_mail().as_bytes())

    def broken(path, data):
        raise OSError("kaputt")
    monkeypatch.setattr(fritzmail, "_write_file", broken)
    with pytest.raises(OSError):
        fritzmail.save_delivery(name, mail, util.now())
    assert fritzmail.pending_deliveries(name) == [] and os.listdir(fritzmail.work_dir(name)) == []


def test_failed_archive_is_retried_later(mailbox, monkeypatch):
    name, password = _add(mailbox)
    _send(mailbox, name, password, _mail())

    def broken(*args):
        raise RuntimeError("borg create: Repo gesperrt")
    original = fritzmail.create_archive
    monkeypatch.setattr(fritzmail, "create_archive", broken)
    mailbox.tick()
    assert mailbox.errors() == {name: "borg create: Repo gesperrt"}
    assert len(fritzmail.pending_deliveries(name)) == 1
    statuses = archivestatus.ArchiveStatus(mailbox.core.store, device_errors=mailbox.errors)
    statuses.refresh()
    assert statuses.status()[name]["state"] == "fehler"
    monkeypatch.setattr(fritzmail, "create_archive", original)
    mailbox.tick()
    assert _archives(name) == [], "erst nach der Wartezeit erneut"
    monkeypatch.setattr(fritzmail, "RETRY_SECONDS", 0)
    memories = util.read_json(fritzmail.state_file(), {})
    memories[name]["retry_at"] = util.iso(util.now())
    util.write_json(fritzmail.state_file(), memories)
    mailbox.tick()
    assert len(_archives(name)) == 1 and mailbox.errors() == {}


def test_borg_error_is_reported(mailbox, monkeypatch):
    name, password = _add(mailbox)
    _send(mailbox, name, password, _mail())
    delivery = fritzmail.pending_deliveries(name)[0]
    monkeypatch.setattr(repo, "REPO", repo.REPO + "-fehlt")
    with pytest.raises(RuntimeError, match="borg create"):
        fritzmail.create_archive(mailbox.core, name, delivery, util.now())


def test_removal_and_loop(mailbox, monkeypatch):
    name, password = _add(mailbox)
    assert not fritzmail.remove_work_dir("fehlt")
    _send(mailbox, name, password, _mail())
    assert fritzmail.remove_work_dir(name) and fritzmail.pending_deliveries(name) == []
    stopping = threading.Event()
    ticks = []
    monkeypatch.setattr(mailbox, "tick", lambda: ticks.append(1) or stopping.set())
    monkeypatch.setattr(mailbox, "serve", lambda: None)
    mailbox.start(stopping)
    assert stopping.wait(5) and ticks


def test_port_in_use_is_logged(mailbox, caplog):
    caplog.set_level(logging.INFO, logger="borg")
    assert mailbox.serve(port=mailbox.port) is None
    assert "nicht gestartet" in caplog.text


def test_export_password_lives_in_the_vault(mounted):
    st = store.Store()
    st.upsert({"name": "7520", "kind": "fritzbox", "export_password": "geheim", "store_decrypted": True})
    c = st.get("fritzbox-7520")
    assert c["store_decrypted"] is True and "export_password" not in c
    assert passwords.export_password("fritzbox-7520") == "geheim" and store.public_view(c)["export_password_set"] is True
    assert "geheim" not in open(store.CLIENTS_FILE).read()
    assert vault.read_json(passwords.EXPORT_PASSWORDS_SECRET, {}) == {"fritzbox-7520": "geheim"}
    st.upsert({"title": "Flur", "export_password": ""}, original_name="fritzbox-7520")
    assert passwords.export_password("fritzbox-7520") == "geheim", "leer behält das Kennwort"
    for bad in ("x" * 129, "mit\nzeile"):
        with pytest.raises(store.ValidationError, match="Kennwort der Sicherungsdatei"):
            st.upsert({"export_password": bad}, original_name="fritzbox-7520")
    st.upsert({"export_password": "-"}, original_name="fritzbox-7520")
    assert passwords.export_password("fritzbox-7520") == ""
    st.upsert({"export_password": "-"}, original_name="fritzbox-7520")
    st.upsert({"export_password": "wieder"}, original_name="fritzbox-7520")
    st.delete("fritzbox-7520")
    assert vault.read_json(passwords.EXPORT_PASSWORDS_SECRET, {}) == {}


def _download_fritzbox(archive, client):
    it = downloads.start(archive, "fritzbox", "", [{"name": archive, "checkpoint": False, "client": client}])
    for _ in range(600):
        if it["state"] != "läuft":
            break
        time.sleep(0.05)
        it = downloads.view(it["token"])
    return {**it, **downloads._items[it["token"]]}


def test_backup_is_stored_decrypted_and_downloadable_with_a_new_password(mailbox, caplog):
    caplog.set_level(logging.INFO, logger="borg")
    data = make_export()
    name, password = _add(mailbox, store_decrypted=True, export_password=PASSWORD)
    assert _send(mailbox, name, password, _mail(attachments=(("FRITZ.Box 7520.export", data),))) == {}
    mailbox.tick()
    archive = _archives(name)[0]["name"]
    assert _files(archive) == ["FRITZ.Box 7520.export", "FRITZ.Box 7520.export.vorlage",
                               "FRITZ.Box 7520.export.werte.json", "mail.json", "mail.txt"]
    assert "wlan-schluessel-123" in _extract(archive, "FRITZ.Box 7520.export", "latin-1")
    assert "bitgleich" in caplog.text and PASSWORD not in caplog.text
    assert mailbox.view()["clients"][name]["note"] is None
    it = _download_fritzbox(archive, name)
    assert it["state"] == "bereit", it.get("message")
    assert it["filename"] == archive + "-neues-kennwort.export"
    new = downloads.view(it["token"])["secret"]
    with open(it["path"], "rb") as f:
        assert fritzexport.decrypt(f.read(), new)[2] == VALUES
    with pytest.raises(downloads.DownloadError, match="nur Sicherungen von Fritzboxen"):
        downloads.start("pc-1", "fritzbox", "", [{"name": "pc-1", "checkpoint": False, "client": "pc"}])
    downloads.cleanup()


def test_wrong_export_password_keeps_the_file_encrypted(mailbox):
    data = make_export()
    name, password = _add(mailbox, store_decrypted=True, export_password="falsch")
    _send(mailbox, name, password, _mail(attachments=(("FRITZ.Box 7520.export", data), ("notiz.txt", b"hallo"))))
    mailbox.tick()
    archive = _archives(name)[0]["name"]
    assert _extract(archive, "FRITZ.Box 7520.export", "latin-1").encode("latin-1") == data
    assert "Kennwort" in mailbox.view()["clients"][name]["note"]
    it = _download_fritzbox(archive, name)
    assert it["state"] == "fehler" and "verschlüsselt im Archiv" in it["message"]


def test_decrypting_needs_switch_and_password(mounted, tmp_path):
    (tmp_path / "a.export").write_bytes(make_export())
    assert fritzmail.decrypt_exports({"name": "fritzbox-x"}, str(tmp_path)) is None
    assert "kein Kennwort" in fritzmail.decrypt_exports({"name": "fritzbox-x", "store_decrypted": True}, str(tmp_path))


def _source(st, kind):
    return sources.Sources(core.Core(st)).get(kind)
