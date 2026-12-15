# SPDX-License-Identifier: GPL-3.0-or-later
"""Herkunftsart Borg über SSH: der Client sichert selbst mit borg und meldet sich mit seinem Public-Key an.

Jeder Client steht mit seinem Schlüssel in ``authorized_keys``; erlaubt ist dort nur der Wächter
(``borgsrv.serve``), optional nur von den erlaubten Adressen.
"""

import functools
import os
import re
import subprocess
import tempfile

from ... import naming, sshd, store, supervisor, util
from ...i18n import tr, tr_later
from ..base import Route, Source

AUTH_FILE = os.environ.get("AUTH_FILE", "/etc/ssh/authorized_keys/borg")
SERVE_CMD = "/usr/local/bin/borgsrv-serve"
KEY_RE = re.compile(
    r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com) "
    r"[A-Za-z0-9+/=]+( [^\"\n\r]*)?$"
)
FROM_RE = re.compile(r"^[0-9A-Fa-f.:/,*]+$")


def _ssh_keygen_list(key):
    with tempfile.NamedTemporaryFile("w", suffix=".pub") as f:
        f.write(key + "\n")
        f.flush()
        return subprocess.run(["ssh-keygen", "-l", "-f", f.name], capture_output=True, text=True)


def is_valid_public_key(key):
    """Ist das ein Public-Key, den ssh-keygen versteht?"""
    return bool(KEY_RE.match(key)) and _ssh_keygen_list(key).returncode == 0


@functools.lru_cache(maxsize=256)
def fingerprint(key):
    """SHA256-Fingerabdruck (zwischengespeichert: die Oberfläche fragt ihn bei jedem Statusabruf ab)."""
    parts = _ssh_keygen_list(key).stdout.split()
    return parts[1] if len(parts) > 1 else ""


def key_body(key):
    """Der Schlüssel ohne Art und Kommentar (zum Vergleichen)."""
    return key.split()[1]


def validated_public_key(text):
    """Public-Key in einer Zeile mit einfachen Leerzeichen oder Fehler."""
    key = " ".join(str(text or "").split())
    if not is_valid_public_key(key):
        raise store.ValidationError(tr("Public-Key ist kein gültiger SSH-Public-Key (eine Zeile, z. B. "
                                    "'ssh-ed25519 AAAA… kommentar')."))
    return key


def _key_since(client, existing):
    if existing and existing.get("public_key") and key_body(existing["public_key"]) == key_body(client["public_key"]):
        return existing.get("key_since") or existing.get("created_at") or client["created_at"]
    return util.iso(util.now())


def _ensure_key_unused(client, others):
    body = key_body(client["public_key"])
    owner = next((x["name"] for x in others if is_ssh(x) and key_body(x["public_key"]) == body), None)
    if owner:
        raise store.ValidationError(tr("Dieser Public-Key gehört schon zu „{owner}“. Jeder Client braucht einen eigenen Schlüssel.", owner=owner))


def is_ssh(client):
    """Sichert der Client selbst mit borg über SSH?"""
    return (client.get("kind") or SshSource.kind) == SshSource.kind


def has_name_or_key(client_store, name, public_key):
    """Gibt es schon einen Client mit diesem Namen oder einen SSH-Client mit diesem Public-Key?"""
    if client_store.get(name):
        return True
    key = " ".join(str(public_key or "").split())
    if not is_valid_public_key(key):
        return False
    return any(key_body(c["public_key"]) == key_body(key) for c in client_store.clients() if is_ssh(c))


def replace_key(client_store, name, public_key):
    """Public-Key eines SSH-Clients ersetzen (z. B. neues Gerät); liefert (Client, alter Fingerabdruck).

    Name, Archive, Aufbewahrung und Einstellungen bleiben; der alte Schlüssel gilt danach nicht mehr.
    """
    with client_store.lock:
        existing = client_store.get(name)
        if not existing:
            raise store.ValidationError(tr("Client '{name}' gibt es nicht.", name=name))
        if not is_ssh(existing):
            raise store.ValidationError(tr(store.source_class_for(existing).no_key_message))
        new_key = validated_public_key(public_key)
        if key_body(new_key) == key_body(existing["public_key"]):
            raise store.ValidationError(tr("Das ist der bisherige Schlüssel, nichts geändert."))
        client = client_store.modify(name, lambda c: {**c, "public_key": new_key, "key_since": util.iso(util.now())},
                                     check=_ensure_key_unused)
        return client, fingerprint(existing["public_key"])


def authorized_keys_line(c):
    """Zeile in authorized_keys: nur der Wächter, optional nur von erlaubten Adressen."""
    opts = f'restrict,command="{SERVE_CMD} --client {c["name"]}"'
    if c.get("allowed_from"):
        opts += f',from="{c["allowed_from"]}"'
    return f"{opts} {c['public_key']}"


def write_authorized_keys(clients, mounted):
    """authorized_keys neu schreiben. Ohne eingehängte Platte: leer, damit
    nie in den Container statt auf die Platte geschrieben wird."""
    lines = [authorized_keys_line(c) for c in clients if is_ssh(c)] if mounted else []
    os.makedirs(os.path.dirname(AUTH_FILE), exist_ok=True)
    tmp = AUTH_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("".join(line + "\n" for line in lines))
    os.chmod(tmp, 0o644)
    os.replace(tmp, AUTH_FILE)


class SshSource(Source):
    """Rechner, die selbst mit borg über SSH sichern (Standard-Art)."""

    kind = "ssh"
    label = tr_later("SSH")
    display_label = tr_later("Rechner/Server (SSH)")
    add_text = tr_later("Rechner, Server oder NAS sichern mit borg über einen SSH-Key. Die Aufbewahrung regelt die App.")
    foreign_fields = ()
    stores_kind = False

    @classmethod
    def validate(cls, client, existing):
        """Public-Key prüfen und merken, seit wann er gilt."""
        client["public_key"] = validated_public_key(client.get("public_key"))
        client.setdefault("created_at", util.iso(util.now()))
        client["key_since"] = _key_since(client, existing)
        return client

    @classmethod
    def check_conflicts(cls, client, others):
        """Jeder Client braucht einen eigenen Schlüssel."""
        _ensure_key_unused(client, others)

    @classmethod
    def public_fields(cls, client):
        """Fingerabdruck und seit wann der Schlüssel gilt."""
        return {"fingerprint": fingerprint(client["public_key"]),
                "key_since": client.get("key_since") or client.get("created_at")}

    @classmethod
    def allows_range(cls, text):
        """sshd versteht in ``from=`` auch Muster wie 10.8.0.*."""
        return bool(FROM_RE.match(text))

    def apply(self, mounted):
        """authorized_keys an die Clients angleichen."""
        write_authorized_keys(self.core.store.clients(), mounted)

    def created_message(self, client):
        """Protokollzeile mit Fingerabdruck."""
        return tr("Client '{name}' angelegt ({fingerprint}).", name=client['name'], fingerprint=fingerprint(client['public_key']))

    def on_updated(self, before, client):
        """Neuer Schlüssel beim Bearbeiten: im Protokoll festhalten."""
        if before.get("public_key") != client["public_key"]:
            _log_key_replaced(client["name"], fingerprint(before["public_key"]), client)

    def setup_info(self, client, secret=None):
        """Befehle für den Rechner: Host-Key eintragen, Verbindung, Backup."""
        host = self.core.lan_host()
        port = supervisor.ssh_port()
        url = f"ssh://borg@{host}:{port}/borg"
        known = f"[{host}]:{port} {sshd.host_key_pub()}"
        example = naming.format_name(self.core.template(), client["name"], util.now(), util.now(), 1)
        script = tr(
            "# 1. Host-Key des Borg Servers eintragen (einmalig)\n"
            "echo '{known}' >> ~/.ssh/known_hosts\n"
            "\n"
            "# 2. Verbindung (z. B. in ~/.profile oder im Backup-Skript)\n"
            "export BORG_RSH='ssh -i ~/.ssh/borg_ha'\n"
            "export BORG_REPO='{url}'\n"
            "\n"
            "# 3. Backup. Der Server benennt das Archiv selbst, z. B.\n"
            "#    {example}\n"
            "#    (kein borg init nötig; abgebrochene Backups setzt der nächste Lauf fort)\n"
            "borg create --stats --compression zstd ::backup /pfad/zu/daten\n"
            "\n"
            "# Wiederherstellen: nur eigene Archive sind sichtbar\n"
            "#   borg list    /    borg extract ::<archiv> [pfad]\n"
            "# Löschen und prune sind gesperrt; die Aufbewahrung regelt die App.",
            known=known, url=url, example=example)
        return {"host": host, "port": port, "repo": url, "known_hosts": known, "script": script,
                "example_name": example}

    def routes(self):
        """Schlüssel ersetzen."""
        return (Route("POST", ("clients", "*", "key"), self._replace_key),)

    def _replace_key(self, request):
        name = request.params[0]
        self.core.existing_client(name)
        client, old_fingerprint = replace_key(self.core.store, name, request.body.get("public_key", ""))
        self.core.clients_changed()
        _log_key_replaced(name, old_fingerprint, client)
        return self.core.client_view(client)


def _log_key_replaced(name, old_fingerprint, client):
    util.log.info(f"Schlüssel für Client '{name}' ersetzt ({old_fingerprint} → "
                  f"{fingerprint(client['public_key'])}); der alte gilt nicht mehr.")
