# SPDX-License-Identifier: GPL-3.0-or-later
"""Clients und Einstellungen, gespeichert in /data (nicht in den App-Optionen).

/data gehört der App und ist in ihren Home-Assistant-Backups enthalten.
"""

import functools
import ipaddress
import os
import re
import subprocess
import tempfile
import threading

from . import identity, naming, util

CLIENTS_FILE = os.path.join(util.DATA_DIR, "clients.json")
SETTINGS_FILE = os.path.join(util.DATA_DIR, "settings.json")
AUTH_FILE = os.environ.get("AUTH_FILE", "/etc/ssh/authorized_keys/borg")

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
KEY_RE = re.compile(
    r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com) "
    r"[A-Za-z0-9+/=]+( [^\"\n\r]*)?$"
)
FROM_RE = re.compile(r"^[0-9A-Fa-f.:/,*]+$")
WITHIN_RE = re.compile(r"^[0-9]+[Hdwmy]$")
CHECK_VALUES = ("never", "daily", "mon", "tue", "wed", "thu", "fri", "sat", "sun")
KEEP_KEYS = ("hourly", "daily", "weekly", "monthly", "yearly")

# Aufbewahrung: None = alles behalten (Clients können selbst nichts löschen)
PRESETS = {
    "alle": None,
    "standard": {"daily": 7, "weekly": 4, "monthly": 12},
    "lang": {"daily": 14, "weekly": 8, "monthly": 24, "yearly": 5},
    "custom": {},
}

DEFAULT_CLIENT = {
    "retention": "standard",
    "keep": {},
    "keep_within": "",
    "overdue_hours": 26,
    "allowed_from": "",
}
# Felder bis 0.4.6, die es im gemeinsamen Repo nicht mehr gibt
OBSOLETE = ("append_only", "storage_quota", "passphrase", "prune_glob", "compact", "check", "check_data")
RESERVED = ("homeassistant",)
SERVE_CMD = "/usr/local/bin/borgsrv-serve"

DEFAULT_SETTINGS = {
    "client_host": "",
    "archive_template": naming.DEFAULT_TEMPLATE,
    "check": "sun",
    "check_data": False,
    "buffer_gib": 20,
    # HA-Speicherort auch aus dem LAN (für ein Home Assistant auf einem anderen Host)
    "ha_lan": False,
    "ha_lan_from": "",
    # Eigener MQTT-Broker (leer = der von Home Assistant auf diesem Host)
    "mqtt_host": "",
    "mqtt_port": 1883,
    "mqtt_user": "",
    "mqtt_password": "",
    "mqtt_tls": False,
}
BUFFER_GIB_MAX = 2000


class ValidationError(ValueError):
    pass


def _key_ok(key):
    if not KEY_RE.match(key):
        return False
    with tempfile.NamedTemporaryFile("w", suffix=".pub") as f:
        f.write(key + "\n")
        f.flush()
        return subprocess.run(["ssh-keygen", "-l", "-f", f.name], capture_output=True).returncode == 0


@functools.lru_cache(maxsize=256)
def fingerprint(key):
    """SHA256-Fingerabdruck (zwischengespeichert: die Oberfläche fragt ihn bei jedem Statusabruf ab)."""
    with tempfile.NamedTemporaryFile("w", suffix=".pub") as f:
        f.write(key + "\n")
        f.flush()
        out = subprocess.run(["ssh-keygen", "-l", "-f", f.name], capture_output=True, text=True).stdout
    parts = out.split()
    return parts[1] if len(parts) > 1 else ""


def keep_rules(client):
    """Effektive keep-Regeln eines Clients (leer = App pruned nicht)."""
    preset = client.get("retention", "alle")
    if preset == "custom":
        rules = {k: int(v) for k, v in (client.get("keep") or {}).items() if k in KEEP_KEYS and int(v) > 0}
    else:
        rules = dict(PRESETS.get(preset) or {})
    return rules


def validate(data, existing=None):
    """Eingaben prüfen und einen vollständigen Client-Datensatz zurückgeben."""
    c = dict(DEFAULT_CLIENT)
    if existing:
        c.update(existing)
    c.update({k: v for k, v in data.items() if v is not None})
    for k in OBSOLETE:
        c.pop(k, None)
    if c.get("retention") == "client":
        c["retention"] = "alle"

    name = str(c.get("name", "")).strip()
    if name in RESERVED:
        raise ValidationError(f"Der Name „{name}“ ist für die Backups von Home Assistant reserviert.")
    if not NAME_RE.match(name):
        raise ValidationError("Name: nur a–z, 0–9, - und _, beginnt mit Buchstabe/Ziffer, max. 32 Zeichen.")
    c["name"] = name

    key = " ".join(str(c.get("public_key", "")).split())
    if not _key_ok(key):
        raise ValidationError("Public-Key ist kein gültiger SSH-Public-Key (eine Zeile, z. B. 'ssh-ed25519 AAAA… kommentar').")
    c["public_key"] = key

    if c.get("retention") not in PRESETS:
        raise ValidationError("Unbekannte Aufbewahrung.")
    keep = {}
    for k in KEEP_KEYS:
        v = (c.get("keep") or {}).get(k)
        if v in (None, ""):
            continue
        try:
            v = int(v)
        except (TypeError, ValueError) as e:
            raise ValidationError(f"keep_{k} muss eine Zahl sein.") from e
        if v < 0:
            raise ValidationError(f"keep_{k} darf nicht negativ sein.")
        if v:
            keep[k] = v
    c["keep"] = keep
    within = str(c.get("keep_within") or "").strip()
    if within and not WITHIN_RE.match(within):
        raise ValidationError("„Alles behalten jünger als“: z. B. 7d, 48H, 3m, 1y.")
    c["keep_within"] = within
    if c["retention"] == "custom" and not keep and not within:
        raise ValidationError("Eigene Aufbewahrung braucht mindestens eine Regel (sonst würde alles gelöscht).")

    try:
        c["overdue_hours"] = int(c.get("overdue_hours") or 0)
    except (TypeError, ValueError) as e:
        raise ValidationError("Überfällig nach: Stunden als Zahl.") from e
    if not 0 <= c["overdue_hours"] <= 24 * 90:
        raise ValidationError("Überfällig nach: 0 bis 2160 Stunden.")

    frm = str(c.get("allowed_from") or "").replace(" ", "")
    if frm and not FROM_RE.match(frm):
        raise ValidationError("Erlaubte Adressen: IPs oder Netze, mit Komma getrennt.")
    c["allowed_from"] = frm

    c.setdefault("created_at", util.iso(util.now()))
    return c


def public_view(c):
    """Client für die Oberfläche."""
    v = dict(c)
    v["fingerprint"] = fingerprint(c["public_key"])
    v["keep_effective"] = keep_rules(c)
    return v


def mirror():
    """Geänderte Identität auf die Platte spiegeln (siehe identity.py)."""
    try:
        identity.save()
    except OSError as e:
        util.log.warning(f"Identität auf der Platte nicht aktualisiert: {e}")


def lan_networks(text):
    """„192.168.178.0/24, 10.0.0.5“ -> Liste von Netzen; ValueError bei Unsinn."""
    return [ipaddress.ip_network(p.strip(), strict=False) for p in (text or "").split(",") if p.strip()]


def public_settings(s):
    """Einstellungen für die Oberfläche: das MQTT-Passwort verlässt die App nicht."""
    v = {k: val for k, val in s.items() if k != "mqtt_password"}
    v["mqtt_password_set"] = bool(s.get("mqtt_password"))
    return v


def mqtt_config(s):
    """Eigener Broker aus den Einstellungen oder None (dann der vom Supervisor)."""
    if not s.get("mqtt_host"):
        return None
    return {"host": s["mqtt_host"], "port": int(s.get("mqtt_port") or 1883), "username": s.get("mqtt_user") or "",
            "password": s.get("mqtt_password") or "", "ssl": bool(s.get("mqtt_tls"))}


class Store:
    def __init__(self):
        self.lock = threading.RLock()

    # Clients -------------------------------------------------------------
    def clients(self):
        with self.lock:
            out = []
            for c in util.read_json(CLIENTS_FILE, []):
                c = {k: v for k, v in c.items() if k not in OBSOLETE}
                if c.get("retention") == "client":
                    c["retention"] = "alle"
                out.append(c)
            return out

    def client_names(self):
        """Alle Clientnamen samt Home Assistant (zum eindeutigen Lesen der Archivnamen)."""
        return sorted({c["name"] for c in self.clients()} | set(RESERVED))

    def get(self, name):
        return next((c for c in self.clients() if c["name"] == name), None)

    def upsert(self, data, original_name=None):
        with self.lock:
            clients = self.clients()
            if original_name:
                existing = next((c for c in clients if c["name"] == original_name), None)
                if not existing:
                    raise ValidationError(f"Client '{original_name}' gibt es nicht.")
            else:
                existing = None
                name = str(data.get("name", "")).strip()
                if any(x["name"] == name for x in clients):
                    raise ValidationError(f"Einen Client „{name}“ gibt es schon. Namen müssen eindeutig sein.")
            c = validate(data, existing)
            if original_name and c["name"] != original_name:
                raise ValidationError("Der Name lässt sich nachträglich nicht ändern (er steckt in den Archivnamen).")
            key_body = c["public_key"].split()[1]
            dup = next((x["name"] for x in clients if x["name"] != c["name"]
                        and x["public_key"].split()[1] == key_body), None)
            if dup:
                raise ValidationError(f"Dieser Public-Key gehört schon zu „{dup}“. Jeder Client braucht einen eigenen Schlüssel.")
            clients = [x for x in clients if x["name"] != c["name"]] + [c]
            clients.sort(key=lambda x: x["name"])
            util.write_json(CLIENTS_FILE, clients)
            mirror()
            return c

    def delete(self, name):
        with self.lock:
            clients = self.clients()
            if not any(c["name"] == name for c in clients):
                raise ValidationError(f"Client '{name}' gibt es nicht.")
            util.write_json(CLIENTS_FILE, [c for c in clients if c["name"] != name])
            mirror()

    # Einstellungen -------------------------------------------------------
    def settings(self):
        s = dict(DEFAULT_SETTINGS)
        s.update(util.read_json(SETTINGS_FILE, {}))
        if s.get("archive_template") == naming.OLD_DEFAULT:
            s["archive_template"] = naming.DEFAULT_TEMPLATE
        return s

    def set_settings(self, data):
        with self.lock:
            s = self.settings()
            host = str(data.get("client_host", s["client_host"]) or "").strip()
            if host and not re.match(r"^[A-Za-z0-9.:\-\[\]]{1,253}$", host):
                raise ValidationError("Adresse: Hostname oder IP ohne Port.")
            s["client_host"] = host
            before = s["archive_template"]
            try:
                s["archive_template"] = naming.validate(data.get("archive_template", s["archive_template"]))
            except naming.TemplateError as e:
                raise ValidationError(str(e)) from e
            if s["archive_template"] != before:   # frühere Schemata merken: abgebrochenes Umbenennen fortsetzen
                hist = [before] + [t for t in s.get("template_history", []) if t not in (before, s["archive_template"])]
                s["template_history"] = hist[:5]
            check = data.get("check", s["check"])
            if check not in CHECK_VALUES:
                raise ValidationError("Unbekannter Prüftag.")
            s["check"] = check
            s["check_data"] = bool(data.get("check_data", s["check_data"]))
            try:
                gib = int(data.get("buffer_gib", s["buffer_gib"]))
            except (TypeError, ValueError) as e:
                raise ValidationError("Puffer: ganze Zahl in GiB.") from e
            if not 1 <= gib <= BUFFER_GIB_MAX:
                raise ValidationError(f"Puffer: 1 bis {BUFFER_GIB_MAX} GiB.")
            s["buffer_gib"] = gib
            self._set_network(s, data)
            util.write_json(SETTINGS_FILE, s)
            mirror()
            return s

    @staticmethod
    def _set_network(s, data):
        """HA-Speicherort im LAN und eigener MQTT-Broker."""
        s["ha_lan"] = bool(data.get("ha_lan", s["ha_lan"]))
        frm = str(data.get("ha_lan_from", s["ha_lan_from"]) or "").replace(" ", "")
        try:
            lan_networks(frm)
        except ValueError as e:
            raise ValidationError("HA im LAN, erlaubte Adressen: IPs oder Netze, mit Komma getrennt.") from e
        s["ha_lan_from"] = frm
        host = str(data.get("mqtt_host", s["mqtt_host"]) or "").strip()
        if host and not re.match(r"^[A-Za-z0-9.:\-\[\]]{1,253}$", host):
            raise ValidationError("MQTT-Broker: Hostname oder IP ohne Port.")
        s["mqtt_host"] = host
        try:
            port = int(data.get("mqtt_port", s["mqtt_port"]) or 1883)
        except (TypeError, ValueError) as e:
            raise ValidationError("MQTT-Port: Zahl.") from e
        if not 1 <= port <= 65535:
            raise ValidationError("MQTT-Port: 1 bis 65535.")
        s["mqtt_port"] = port
        s["mqtt_user"] = str(data.get("mqtt_user", s["mqtt_user"]) or "").strip()
        pw = data.get("mqtt_password")
        if pw:                                  # leer = unverändert
            s["mqtt_password"] = str(pw)
        if not s["mqtt_user"] or not host:
            s["mqtt_password"] = ""
        s["mqtt_tls"] = bool(data.get("mqtt_tls", s["mqtt_tls"]))


def authorized_keys_line(c):
    opts = f'restrict,command="{SERVE_CMD} --client {c["name"]}"'
    if c.get("allowed_from"):
        opts += f',from="{c["allowed_from"]}"'
    return f"{opts} {c['public_key']}"


def write_authorized_keys(clients, mounted):
    """authorized_keys neu schreiben. Ohne eingehängte Platte: leer, damit
    nie in den Container statt auf die Platte geschrieben wird."""
    lines = [authorized_keys_line(c) for c in clients] if mounted else []
    os.makedirs(os.path.dirname(AUTH_FILE), exist_ok=True)
    tmp = AUTH_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("".join(line + "\n" for line in lines))
    os.chmod(tmp, 0o644)
    os.replace(tmp, AUTH_FILE)
