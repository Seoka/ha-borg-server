# SPDX-License-Identifier: GPL-3.0-or-later
"""Briefkasten für Fritzboxen: Sicherungen per Push-Service-Mail annehmen und als Archiv ablegen.

Der Push-Service „Einstellungen sichern“ einer FRITZ!Box schickt die Sicherungsdatei per Mail,
vor jedem FRITZ!OS-Update und vor dem Zurücksetzen auf Werkseinstellungen. Die App nimmt diese
Mails mit einem kleinen SMTP-Empfänger an (``CONTAINER_PORT``, nach außen nur, wenn in der
Oberfläche ein Port festgelegt ist):

* nur aus privaten Netzen und nur von den erlaubten Adressen des Clients,
* nur nach Anmeldung (AUTH PLAIN oder LOGIN) mit Benutzername = Name des Fritzbox-Clients und
  dem Kennwort, das die App beim Anlegen erzeugt (gespeichert ist nur sein Hash, siehe ``store``),
* ohne Verschlüsselung der Verbindung; die Sicherungsdatei selbst ist mit dem Kennwort
  verschlüsselt, das in der Fritzbox für den Push-Service vergeben wird.

Eine Mail mit Anhang landet zuerst als Lieferung auf der Platte (``.borgsrv/fritzbox/<client>/``);
erst danach bestätigt die App den Empfang. Der Hintergrund-Thread schreibt jede Lieferung als eigenes
Archiv ins gemeinsame Repo (Anhänge, ``mail.txt`` und ``mail.json``) und löscht sie danach.
Mails ohne Anhang (z. B. die Testmail beim Einrichten) werden nur als „letzte Mail“ vermerkt.
"""

import base64
import binascii
import datetime as dt
import email
import email.policy
import email.utils
import hmac
import ipaddress
import json
import os
import re
import shutil
import socketserver
import subprocess
import threading

from . import fritzexport, repo, store, util

CONTAINER_PORT = int(os.environ.get("FRITZ_MAIL_PORT", "2525"))
MAX_MESSAGE_BYTES = 32 * 2**20
MAX_LINE_BYTES = 64 * 1024
MAX_AUTH_FAILURES = 3
MAX_RECIPIENTS = 20
IDLE_TIMEOUT_SECONDS = 120
TICK_SECONDS = int(os.environ.get("FRITZ_MAIL_TICK_SECONDS", "30"))
RETRY_SECONDS = int(os.environ.get("FRITZ_MAIL_RETRY_SECONDS", "600"))
COMPRESSION = "auto,zstd,3"
MAIL_JSON = "mail.json"
MAIL_TEXT = "mail.txt"
RESERVED_NAMES = (MAIL_JSON, MAIL_TEXT)
SUBJECT_MAX = 200
UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9 ._()+,=@-]")
HOSTNAME = "borg-server"


class Rejected(Exception):
    """SMTP-Antwort für einen abgelehnten Befehl (Code und Text)."""

    def __init__(self, code, text):
        super().__init__(f"{code} {text}")
        self.code = code
        self.text = text


def state_file():
    """Letzte Mail, letztes Archiv und Fehler je Fritzbox-Client (auf der Platte, gehört zum Repo)."""
    return os.path.join(repo.WORK, "fritzbox.json")


def work_dir(client_name):
    """Ordner mit den noch nicht archivierten Lieferungen eines Fritzbox-Clients."""
    return os.path.join(repo.WORK, "fritzbox", client_name)


def remove_work_dir(client_name):
    """Noch nicht archivierte Lieferungen eines entfernten Clients löschen; True, wenn es welche gab."""
    path = work_dir(client_name)
    if not os.path.isdir(path):
        return False
    shutil.rmtree(path, ignore_errors=True)
    return True


def safe_filename(name, taken):
    """Dateiname eines Anhangs ohne Pfad und Sonderzeichen, eindeutig gegenüber ``taken``."""
    base = UNSAFE_CHARS.sub("_", os.path.basename(str(name or "").replace("\\", "/"))).strip(" .") or "anhang"
    base = base[:120]
    candidate, n = base, 2
    while candidate in taken or candidate in RESERVED_NAMES:
        stem, dot, ext = base.rpartition(".")
        candidate = f"{stem}-{n}.{ext}" if dot and stem else f"{base}-{n}"
        n += 1
    return candidate


def _one_line(text, limit=SUBJECT_MAX):
    return " ".join(str(text or "").split())[:limit]


def parse_message(raw):
    """Mail zerlegen: Betreff, Absender, Datum, Text und Anhänge als [(Dateiname, Bytes)]."""
    message = email.message_from_bytes(raw, policy=email.policy.default)
    attachments, taken = [], set()
    for part in message.walk():
        if part.is_multipart() or (part.get_content_disposition() != "attachment" and not part.get_filename()):
            continue
        data = part.get_payload(decode=True) or b""
        name = safe_filename(part.get_filename(), taken)
        taken.add(name)
        attachments.append((name, data))
    body = message.get_body(preferencelist=("plain",))
    text = body.get_content() if body is not None else ""
    return {"subject": _one_line(message.get("subject")), "from": _one_line(message.get("from")),
            "date": _one_line(message.get("date")), "text": text, "attachments": attachments}


def _write_file(path, data):
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def save_delivery(client_name, mail, received_at):
    """Mail mit Anhängen als Lieferung auf die Platte schreiben (vollständig oder gar nicht); liefert den Ordner."""
    base = work_dir(client_name)
    os.makedirs(base, mode=0o700, exist_ok=True)
    stamp = received_at.strftime("%Y%m%d-%H%M%S-%f")
    partial = os.path.join(base, f".neu-{stamp}")
    final = os.path.join(base, stamp)
    os.makedirs(partial, mode=0o700)
    try:
        for name, data in mail["attachments"]:
            _write_file(os.path.join(partial, name), data)
        if mail["text"].strip():
            _write_file(os.path.join(partial, MAIL_TEXT), mail["text"].encode())
        info = {"received_at": util.iso(received_at), "subject": mail["subject"], "from": mail["from"],
                "date": mail["date"], "attachments": [{"name": n, "bytes": len(d)} for n, d in mail["attachments"]]}
        _write_file(os.path.join(partial, MAIL_JSON), json.dumps(info, indent=2, ensure_ascii=False).encode())
        os.rename(partial, final)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return final


def pending_deliveries(client_name):
    """Fertige, noch nicht archivierte Lieferungen eines Clients, älteste zuerst."""
    base = work_dir(client_name)
    if not os.path.isdir(base):
        return []
    return [os.path.join(base, d) for d in sorted(os.listdir(base))
            if not d.startswith(".") and os.path.isdir(os.path.join(base, d))]


def _hand_to_borg(path):
    uid, gid = repo.borg_ids()
    os.chown(path, uid, gid)
    for name in os.listdir(path):
        os.chown(os.path.join(path, name), uid, gid)


def create_archive(client_name, delivery, template, clients, now):
    """Eine Lieferung als Archiv ins Repo schreiben (Aufrufer hält ``repo.write_lock``); liefert den Namen."""
    info = util.read_json(os.path.join(delivery, MAIL_JSON), {})
    files = sorted(os.listdir(delivery))
    _hand_to_borg(delivery)
    name = repo.new_archive_name(template, client_name, clients, now)
    comment = "Fritzbox: " + (info.get("subject") or "Sicherung per Mail")
    cmd = ["su-exec", util.BORG_USER, "borg", "create", "--lock-wait", repo.LOCK_WAIT, "--compression", COMPRESSION,
           "--comment", comment, f"{repo.REPO}::{name}", *files]
    r = subprocess.run(cmd, cwd=delivery, capture_output=True, text=True, env={**os.environ, **util.borg_env()},
                       timeout=3600)
    if r.returncode not in (0, 1):
        raise RuntimeError(f"borg create: {repo.short_error(r)}")
    return name


def decrypt_exports(client, delivery):
    """Sicherungsdateien der Lieferung entschlüsseln, wenn der Client es will. Ergebnis: Hinweis oder None."""
    if not client.get("store_decrypted"):
        return None
    password = store.export_password(client["name"])
    if not password:
        return "Entschlüsselt ablegen ist an, aber kein Kennwort der Sicherungsdatei hinterlegt."
    notes = []
    for name in sorted(os.listdir(delivery)):
        path = os.path.join(delivery, name)
        if name in (MAIL_JSON, MAIL_TEXT) or not os.path.isfile(path) or os.path.exists(
                path + fritzexport.TEMPLATE_SUFFIX) or name.endswith((fritzexport.TEMPLATE_SUFFIX,
                                                                      fritzexport.VALUES_SUFFIX)):
            continue
        with open(path, "rb") as f:
            if not fritzexport.is_export(f.read(256)):
                continue
        try:
            count = fritzexport.store_decrypted(path, password)
            util.log.info(f"[{client['name']}] {name}: {count} Werte entschlüsselt (Wiederverschlüsseln bitgleich).")
        except fritzexport.ExportError as e:
            util.log.warning(f"[{client['name']}] {name} bleibt verschlüsselt: {e}")
            notes.append(f"{name}: {e}")
    return "; ".join(notes) or None


def address_allowed(client, address):
    """Darf ``address`` für diesen Client einliefern? Nur private Netze und die erlaubten Adressen des Clients."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if not (ip.is_private or ip.is_loopback):
        return False
    allowed = client.get("allowed_from") or ""
    if store.allowed_mode(client) == store.ALLOWED_ANY or not allowed:
        return True
    return any(ip in network for network in store.lan_networks(allowed))


class Session:
    """Ein SMTP-Gespräch, unabhängig vom Socket (``reply`` schreibt eine Antwort, ``read_line`` liest eine Zeile)."""

    def __init__(self, mailbox, peer, read_line, reply):
        self.mailbox = mailbox
        self.peer = peer
        self.read_line = read_line
        self.reply = reply
        self.client = None
        self.auth_failures = 0
        self.sender = None
        self.recipients = []

    def run(self):
        """Gespräch führen, bis QUIT, Verbindungsende oder zu viele Fehlversuche."""
        if not self._peer_is_private():
            self.reply(554, "Nur aus dem Heimnetz.")
            return
        self.reply(220, f"{HOSTNAME} ESMTP Briefkasten für Fritzbox-Sicherungen")
        while True:
            line = self.read_line()
            if line is None:
                return
            verb, _, argument = line.decode("utf-8", "replace").rstrip("\r\n").partition(" ")
            handler = getattr(self, "_cmd_" + verb.upper(), None) if verb.isalpha() else None
            try:
                if handler is None:
                    raise Rejected(502, "Befehl unbekannt.")
                if handler(argument.strip()) is False:
                    return
            except Rejected as e:
                self.reply(e.code, e.text)
                if self.auth_failures >= MAX_AUTH_FAILURES:
                    return

    def _peer_is_private(self):
        try:
            ip = ipaddress.ip_address(self.peer)
        except ValueError:
            return False
        return ip.is_private or ip.is_loopback

    def _cmd_EHLO(self, argument):
        self._reset()
        self.reply(250, [HOSTNAME, f"SIZE {MAX_MESSAGE_BYTES}", "8BITMIME", "AUTH PLAIN LOGIN"])

    def _cmd_HELO(self, argument):
        self._reset()
        self.reply(250, HOSTNAME)

    def _cmd_NOOP(self, argument):
        self.reply(250, "OK")

    def _cmd_RSET(self, argument):
        self._reset()
        self.reply(250, "OK")

    def _cmd_QUIT(self, argument):
        self.reply(221, "Tschüss.")
        return False

    def _cmd_AUTH(self, argument):
        if self.client:
            raise Rejected(503, "Schon angemeldet.")
        mechanism, _, initial = argument.partition(" ")
        if mechanism.upper() == "PLAIN":
            user, password = self._plain_credentials(initial)
        elif mechanism.upper() == "LOGIN":
            user, password = self._login_credentials(initial)
        else:
            raise Rejected(504, "Nur PLAIN oder LOGIN.")
        self._log_in(user, password)

    def _plain_credentials(self, initial):
        if not initial:
            self.reply(334, "")
            initial = self._read_auth_answer()
        parts = self._decoded(initial).split("\0")
        if len(parts) != 3:
            raise self._auth_failed("Anmeldung unvollständig.")
        return parts[1], parts[2]

    def _login_credentials(self, initial):
        if not initial:
            self.reply(334, "VXNlcm5hbWU6")
            initial = self._read_auth_answer()
        user = self._decoded(initial)
        self.reply(334, "UGFzc3dvcmQ6")
        return user, self._decoded(self._read_auth_answer())

    def _read_auth_answer(self):
        line = self.read_line()
        if line is None or line.strip() == b"*":
            raise Rejected(501, "Anmeldung abgebrochen.")
        return line.decode("ascii", "replace").strip()

    def _decoded(self, text):
        try:
            return base64.b64decode(text, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError) as e:
            raise self._auth_failed("Anmeldung nicht lesbar.") from e

    def _auth_failed(self, text):
        self.auth_failures += 1
        return Rejected(535, text)

    def _log_in(self, user, password):
        client = self.mailbox.client_for_login(user, password)
        if not client:
            util.log.warning(f"Fritzbox-Briefkasten: Anmeldung als „{_one_line(user, 40)}“ von {self.peer} abgelehnt.")
            raise self._auth_failed("Benutzername oder Kennwort falsch.")
        if not address_allowed(client, self.peer):
            util.log.warning(f"[{client['name']}] Fritzbox-Briefkasten: Adresse {self.peer} ist nicht erlaubt.")
            raise self._auth_failed("Von dieser Adresse nicht erlaubt.")
        self.client = client
        self.reply(235, "Angemeldet.")

    def _cmd_MAIL(self, argument):
        if not self.client:
            raise Rejected(530, "Erst anmelden.")
        if not argument.upper().startswith("FROM:"):
            raise Rejected(501, "MAIL FROM:<adresse>")
        size = re.search(r"\bSIZE=(\d+)", argument, re.IGNORECASE)
        if size and int(size.group(1)) > MAX_MESSAGE_BYTES:
            raise Rejected(552, "Mail zu groß.")
        self.sender = argument[5:].strip()
        self.recipients = []
        self.reply(250, "OK")

    def _cmd_RCPT(self, argument):
        if self.sender is None:
            raise Rejected(503, "Erst MAIL FROM.")
        if not argument.upper().startswith("TO:"):
            raise Rejected(501, "RCPT TO:<adresse>")
        if len(self.recipients) >= MAX_RECIPIENTS:
            raise Rejected(452, "Zu viele Empfänger.")
        self.recipients.append(argument[3:].strip())
        self.reply(250, "OK")

    def _cmd_DATA(self, argument):
        if not self.recipients:
            raise Rejected(503, "Erst RCPT TO.")
        self.reply(354, "Mail senden, Ende mit <CRLF>.<CRLF>")
        raw = self._read_data()
        try:
            if raw is None:
                raise Rejected(552, "Mail zu groß.")
            self.reply(250, self.mailbox.deliver(self.client, raw))
        finally:
            self._reset()

    def _read_data(self):
        lines, total, too_big = [], 0, False
        while True:
            line = self.read_line()
            if line is None:
                raise ConnectionError("Verbindung während DATA abgebrochen")
            if line.rstrip(b"\r\n") == b".":
                return None if too_big else b"".join(lines)
            if line.startswith(b"."):
                line = line[1:]
            total += len(line)
            too_big = too_big or total > MAX_MESSAGE_BYTES
            if not too_big:
                lines.append(line)

    def _reset(self):
        self.sender = None
        self.recipients = []


class _Handler(socketserver.StreamRequestHandler):
    timeout = IDLE_TIMEOUT_SECONDS

    def handle(self):
        session = Session(self.server.mailbox, self.client_address[0], self._read_line, self._reply)
        try:
            session.run()
        except (ConnectionError, TimeoutError, OSError):
            return

    def _read_line(self):
        line = self.rfile.readline(MAX_LINE_BYTES + 1)
        if not line or len(line) > MAX_LINE_BYTES:
            return None
        return line

    def _reply(self, code, text):
        lines = text if isinstance(text, list) else [text]
        out = "".join(f"{code}{'-' if i < len(lines) - 1 else ' '}{t}\r\n" for i, t in enumerate(lines))
        self.wfile.write(out.encode())
        self.wfile.flush()


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


class Mailbox:
    """SMTP-Empfänger und Hintergrund-Thread, der die Lieferungen als Archive ins Repo schreibt."""

    def __init__(self, st, template_fn, client_names_fn, on_change, repo_turn, disk_lock):
        self.store = st
        self.template = template_fn
        self.client_names = client_names_fn
        self.on_change = on_change
        self.repo_turn = repo_turn
        self.disk_lock = disk_lock
        self.archiving = None
        self.server = None
        self.wake = threading.Event()
        self._state_lock = threading.Lock()

    def clients(self):
        """Alle Fritzbox-Clients."""
        return [c for c in self.store.clients() if store.is_fritzbox(c)]

    def client_for_login(self, user, password):
        """Fritzbox-Client zu Benutzername und Kennwort oder None."""
        client = self.store.get(str(user or "").strip())
        if not client or not store.is_fritzbox(client) or not client.get("mail_password_hash") or not password:
            return None
        if not hmac.compare_digest(client["mail_password_hash"], store.hash_token(password)):
            return None
        return client

    def deliver(self, client, raw):
        """Angenommene Mail verarbeiten; liefert den Text der SMTP-Antwort oder wirft ``Rejected``."""
        name = client["name"]
        if not util.is_mounted():
            raise Rejected(451, "Backup-Platte gerade nicht bereit, bitte später erneut senden.")
        try:
            mail = parse_message(raw)
        except Exception as e:
            util.log.warning(f"[{name}] Fritzbox-Mail nicht lesbar: {e}")
            raise Rejected(554, "Mail nicht lesbar.") from e
        received_at = util.now()
        if mail["attachments"]:
            try:
                save_delivery(name, mail, received_at)
            except OSError as e:
                util.log.warning(f"[{name}] Fritzbox-Mail nicht gespeichert: {e}")
                raise Rejected(451, "Speichern fehlgeschlagen, bitte später erneut senden.") from e
        names = ", ".join(n for n, _ in mail["attachments"])
        util.log.info(f"[{name}] Mail von der Fritzbox: „{mail['subject']}“"
                      + (f", Anhang: {names}" if names else ", ohne Anhang"))
        self._remember(name, last_mail={"at": util.iso(received_at), "subject": mail["subject"],
                                        "attachments": [n for n, _ in mail["attachments"]]})
        self.wake.set()
        self.on_change()
        return "Sicherung angenommen." if mail["attachments"] else "Mail angenommen (ohne Anhang, nichts zu sichern)."

    def _remember(self, name, **values):
        with self._state_lock:
            memories = util.read_json(state_file(), {})
            memories.setdefault(name, {}).update(values)
            util.write_json(state_file(), memories)

    def serve(self, port=CONTAINER_PORT):
        """SMTP-Empfänger im Hintergrund starten."""
        try:
            self.server = _Server(("0.0.0.0", port), _Handler)
        except OSError as e:
            util.log.warning(f"Fritzbox-Briefkasten nicht gestartet (Port {port}): {e}")
            return None
        self.server.mailbox = self
        threading.Thread(target=self.server.serve_forever, daemon=True, name="fritzmail").start()
        return self.server

    def start(self, stopping):
        """Empfänger und Hintergrund-Thread starten; enden mit ``stopping``."""
        self.serve()
        threading.Thread(target=self._loop, args=(stopping,), daemon=True, name="fritzbox").start()

    def _loop(self, stopping):
        while not stopping.is_set():
            if self.disk_lock.acquire(blocking=False):
                try:
                    self.tick()
                except Exception as e:
                    util.log.warning(f"Fritzbox-Briefkasten: {e}")
                finally:
                    self.disk_lock.release()
            self.wake.wait(TICK_SECONDS)
            self.wake.clear()
        if self.server:
            self.server.shutdown()

    def tick(self):
        """Ein Durchlauf: alle fälligen Lieferungen als Archive ins Repo schreiben."""
        if not util.is_mounted() or not repo.exists():
            return
        memories = util.read_json(state_file(), {})
        now = util.now()
        for client in self.clients():
            memory = memories.get(client["name"]) or {}
            retry_at = util.parse_time(memory.get("retry_at"))
            if retry_at and now < retry_at:
                continue
            for delivery in pending_deliveries(client["name"]):
                if not self._archive(client, delivery):
                    break

    def _archive(self, client, delivery):
        name = client["name"]
        self.archiving = {"client": name, "since": util.iso(util.now())}
        self.on_change()
        try:
            note = decrypt_exports(client, delivery)
            with self.repo_turn():
                when = util.now()
                archive = create_archive(name, delivery, self.template(), self.client_names(), when)
        except Exception as e:
            util.log.warning(f"[{name}] Fritzbox-Sicherung nicht archiviert: {e}")
            retry = util.iso(util.now() + dt.timedelta(seconds=RETRY_SECONDS))
            self._remember(name, error=str(e), retry_at=retry)
            return False
        finally:
            self.archiving = None
        repo.invalidate()
        shutil.rmtree(delivery, ignore_errors=True)
        self._remember(name, last_archive=util.iso(when), archive=archive, error=None, retry_at=None, note=note)
        util.log.info(f"[{name}] Fritzbox-Sicherung archiviert: {archive}")
        self.on_change()
        return True

    def errors(self):
        """Fehler je Fritzbox-Client (für Zustand und MQTT)."""
        return {name: m["error"] for name, m in self._memories().items() if m.get("error")}

    @staticmethod
    def _memories():
        return util.read_json(state_file(), {}) if util.is_mounted() else {}

    def view(self):
        """Zustand für die Oberfläche: je Client letzte Mail, letztes Archiv, wartende Lieferungen, Fehler."""
        memories = self._memories()
        out = {}
        for client in self.clients():
            m = memories.get(client["name"]) or {}
            waiting = len(pending_deliveries(client["name"])) if util.is_mounted() else 0
            out[client["name"]] = {"last_mail": m.get("last_mail"), "last_archive": m.get("last_archive"),
                                   "waiting": waiting, "error": m.get("error"), "note": m.get("note")}
        return {"archiving": self.archiving, "clients": out, "running": self.server is not None}
