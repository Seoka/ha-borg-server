# SPDX-License-Identifier: GPL-3.0-or-later
"""Clients und Einstellungen, gespeichert in /data (nicht in den App-Optionen).

/data gehört der App und ist in ihren Home-Assistant-Backups enthalten.

Es gibt zwei Arten von Clients: ``ssh`` (Borg über SSH mit Public-Key) und
``ha`` (eine Home-Assistant-Instanz über den Backup-Speicherort, mit Token).
Den HA-Client ``homeassistant`` (das HA, in dem die App läuft) gibt es immer;
sein Token kommt über die Supervisor-Erkennung. Von den Tokens weiterer
HA-Clients steht nur der SHA-256-Hash in ``clients.json``.
"""

import functools
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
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
HOST_RE = re.compile(r"^[A-Za-z0-9.:\-\[\]]{1,253}$")
CHECK_VALUES = ("never", "daily", "mon", "tue", "wed", "thu", "fri", "sat", "sun")
KEEP_KEYS = ("hourly", "daily", "weekly", "monthly", "yearly")
KEEP_UNITS = {"hourly": ("Stunde", "Stunden"), "daily": ("Tag", "Tage"), "weekly": ("Woche", "Wochen"),
              "monthly": ("Monat", "Monate"), "yearly": ("Jahr", "Jahre")}
WITHIN_UNITS = {"H": "hourly", "d": "daily", "w": "weekly", "m": "monthly", "y": "yearly"}
PRESET_LABELS = {"standard": "Standard", "lang": "Lang", "alle": "Alles behalten", "custom": "Eigene Regeln"}

KEEP_EVERYTHING = None
PRESETS = {
    "alle": KEEP_EVERYTHING,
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
FIELDS_REMOVED_IN_0_4_7 = ("append_only", "storage_quota", "passphrase", "prune_glob", "compact", "check",
                           "check_data")
RETENTION_BEFORE_0_4_7 = "client"
KIND_SSH = "ssh"
KIND_HA = "ha"
KINDS = (KIND_SSH, KIND_HA)
LOCAL_HA = "homeassistant"
RESERVED = (LOCAL_HA,)
HA_ONLY_FIELDS = ("token_hash",)
SSH_ONLY_FIELDS = ("public_key", "keep", "keep_within")
SERVE_CMD = "/usr/local/bin/borgsrv-serve"
MAX_TEMPLATE_HISTORY = 5

DEFAULT_SETTINGS = {
    "client_host": "",
    "archive_template": naming.DEFAULT_TEMPLATE,
    "check": "sun",
    "check_data": False,
    "buffer_gib": 20,
    "ha_lan": False,
    "ha_lan_from": "",
    "mqtt_host": "",
    "mqtt_port": 1883,
    "mqtt_user": "",
    "mqtt_password": "",
    "mqtt_tls": False,
}
BUFFER_GIB_MAX = 2000


class ValidationError(ValueError):
    """Eingabe aus der Oberfläche ist ungültig; die Meldung ist für den Nutzer gedacht."""


def _ssh_keygen_list(key):
    with tempfile.NamedTemporaryFile("w", suffix=".pub") as f:
        f.write(key + "\n")
        f.flush()
        return subprocess.run(["ssh-keygen", "-l", "-f", f.name], capture_output=True, text=True)


def _is_valid_public_key(key):
    return bool(KEY_RE.match(key)) and _ssh_keygen_list(key).returncode == 0


@functools.lru_cache(maxsize=256)
def fingerprint(key):
    """SHA256-Fingerabdruck (zwischengespeichert: die Oberfläche fragt ihn bei jedem Statusabruf ab)."""
    parts = _ssh_keygen_list(key).stdout.split()
    return parts[1] if len(parts) > 1 else ""


def is_ha(client):
    """Ist der Client eine Home-Assistant-Instanz (statt Borg über SSH)?"""
    return client.get("kind") == KIND_HA


def local_ha_client():
    """Der HA-Client des eigenen Home Assistant, solange er nie geändert wurde."""
    return {**DEFAULT_CLIENT, "name": LOCAL_HA, "kind": KIND_HA, "retention": "alle", "overdue_hours": 0,
            "created_at": None}


def hash_token(token):
    """SHA-256 eines HA-Tokens (nur der Hash wird gespeichert)."""
    return hashlib.sha256(token.encode()).hexdigest()


def keep_rules(client):
    """Effektive keep-Regeln eines Clients (leer = App pruned nicht)."""
    if is_ha(client):
        return {}
    preset = client.get("retention", "alle")
    if preset == "custom":
        return {k: int(v) for k, v in (client.get("keep") or {}).items() if k in KEEP_KEYS and int(v) > 0}
    return dict(PRESETS.get(preset) or {})


def _amount(n, rule):
    one, many = KEEP_UNITS[rule]
    return f"{n} {one if n == 1 else many}"


def retention_text(client):
    """Aufbewahrung lesbar, z. B. „7 Tage, 52 Wochen, 4 Jahre“ (leere Regeln fehlen)."""
    if is_ha(client):
        return "regelt Home Assistant"
    rules = keep_rules(client)
    within = client.get("keep_within") or ""
    parts = [f"alles der letzten {_amount(int(within[:-1]), WITHIN_UNITS[within[-1]])}"] if within else []
    parts += [_amount(rules[r], r) for r in KEEP_KEYS if rules.get(r)]
    preset = client.get("retention", "alle")
    if preset in ("custom", "alle") and parts:
        return ", ".join(parts)
    label = PRESET_LABELS.get(preset, preset)
    return f"{label}: {', '.join(parts)}" if parts else label


def _without_old_fields(client):
    current = {k: v for k, v in client.items() if k not in FIELDS_REMOVED_IN_0_4_7}
    if current.get("retention") == RETENTION_BEFORE_0_4_7:
        current["retention"] = "alle"
    return current


def _validated_name(client, existing):
    name = str(client.get("name", "")).strip()
    if name in RESERVED and not existing:
        raise ValidationError(f"Der Name „{name}“ ist für die Backups von Home Assistant reserviert.")
    if not NAME_RE.match(name):
        raise ValidationError("Name: nur a–z, 0–9, - und _, beginnt mit Buchstabe/Ziffer, max. 32 Zeichen.")
    return name


def _validated_public_key(client):
    key = " ".join(str(client.get("public_key", "")).split())
    if not _is_valid_public_key(key):
        raise ValidationError("Public-Key ist kein gültiger SSH-Public-Key (eine Zeile, z. B. 'ssh-ed25519 AAAA… kommentar').")
    return key


def _key_body(key):
    return key.split()[1]


def _validated_keep(client):
    keep = {}
    for rule in KEEP_KEYS:
        value = (client.get("keep") or {}).get(rule)
        if value in (None, ""):
            continue
        try:
            value = int(value)
        except (TypeError, ValueError) as e:
            raise ValidationError(f"keep_{rule} muss eine Zahl sein.") from e
        if value < 0:
            raise ValidationError(f"keep_{rule} darf nicht negativ sein.")
        if value:
            keep[rule] = value
    return keep


def _validated_keep_within(client):
    within = str(client.get("keep_within") or "").strip()
    if within and not WITHIN_RE.match(within):
        raise ValidationError("„Alles behalten jünger als“: z. B. 7d, 48H, 3m, 1y.")
    return within


def _validated_overdue_hours(client):
    try:
        hours = int(client.get("overdue_hours") or 0)
    except (TypeError, ValueError) as e:
        raise ValidationError("Überfällig nach: Stunden als Zahl.") from e
    if not 0 <= hours <= 24 * 90:
        raise ValidationError("Überfällig nach: 0 bis 2160 Stunden.")
    return hours


def _validated_allowed_from(client):
    allowed = str(client.get("allowed_from") or "").replace(" ", "")
    if allowed and not FROM_RE.match(allowed):
        raise ValidationError("Erlaubte Adressen: IPs oder Netze, mit Komma getrennt.")
    return allowed


def _validated_kind(data, existing):
    if existing:
        return existing.get("kind") or KIND_SSH
    kind = data.get("kind") or KIND_SSH
    if kind not in KINDS:
        raise ValidationError("Unbekannte Art von Client.")
    return kind


def _validated_ha_allowed_from(client):
    allowed = str(client.get("allowed_from") or "").replace(" ", "")
    try:
        lan_networks(allowed)
    except ValueError as e:
        raise ValidationError("Erlaubte Adressen: IPs oder Netze (z. B. 192.168.1.20 oder 10.0.0.0/24), mit Komma getrennt.") from e
    return allowed


def _validate_ha(client, existing):
    client = {k: v for k, v in client.items() if k not in SSH_ONLY_FIELDS}
    client["name"] = _validated_name(client, existing)
    client.update(kind=KIND_HA, retention="alle", keep={}, keep_within="")
    client["overdue_hours"] = _validated_overdue_hours(client)
    client["allowed_from"] = _validated_ha_allowed_from(client)
    if existing and existing.get("token_hash"):
        client["token_hash"] = existing["token_hash"]
    client.setdefault("created_at", util.iso(util.now()))
    return client


def validate(data, existing=None):
    """Eingaben prüfen und einen vollständigen Client-Datensatz zurückgeben."""
    kind = _validated_kind(data, existing)
    client = dict(DEFAULT_CLIENT)
    if existing:
        client.update(existing)
    client.update({k: v for k, v in data.items() if v is not None and k not in HA_ONLY_FIELDS})
    client = _without_old_fields(client)
    if kind == KIND_HA:
        return _validate_ha(client, existing)
    client.pop("kind", None)

    client["name"] = _validated_name(client, existing)
    client["public_key"] = _validated_public_key(client)
    if client.get("retention") not in PRESETS:
        raise ValidationError("Unbekannte Aufbewahrung.")
    client["keep"] = _validated_keep(client)
    client["keep_within"] = _validated_keep_within(client)
    if client["retention"] == "custom" and not client["keep"] and not client["keep_within"]:
        raise ValidationError("Eigene Aufbewahrung braucht mindestens eine Regel (sonst würde alles gelöscht).")
    client["overdue_hours"] = _validated_overdue_hours(client)
    client["allowed_from"] = _validated_allowed_from(client)
    client.setdefault("created_at", util.iso(util.now()))
    return client


def public_view(c):
    """Client für die Oberfläche (ohne Token-Hash)."""
    v = {k: val for k, val in c.items() if k not in HA_ONLY_FIELDS}
    v["kind"] = c.get("kind") or KIND_SSH
    if is_ha(c):
        v["local"] = c["name"] == LOCAL_HA
        v["has_token"] = v["local"] or bool(c.get("token_hash"))
    else:
        v["fingerprint"] = fingerprint(c["public_key"])
    v["keep_effective"] = keep_rules(c)
    v["retention_text"] = retention_text(c)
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


def _validated_host(value, message):
    host = str(value or "").strip()
    if host and not HOST_RE.match(host):
        raise ValidationError(message)
    return host


def _template_history(settings, previous_template):
    newer = [previous_template] + [t for t in settings.get("template_history", [])
                                   if t not in (previous_template, settings["archive_template"])]
    return newer[:MAX_TEMPLATE_HISTORY]


def _apply_archive_template(settings, data):
    previous = settings["archive_template"]
    try:
        settings["archive_template"] = naming.validate(data.get("archive_template", previous))
    except naming.TemplateError as e:
        raise ValidationError(str(e)) from e
    if settings["archive_template"] != previous:
        settings["template_history"] = _template_history(settings, previous)


def _apply_check(settings, data):
    check = data.get("check", settings["check"])
    if check not in CHECK_VALUES:
        raise ValidationError("Unbekannter Prüftag.")
    settings["check"] = check
    settings["check_data"] = bool(data.get("check_data", settings["check_data"]))


def _apply_buffer_size(settings, data):
    try:
        gib = int(data.get("buffer_gib", settings["buffer_gib"]))
    except (TypeError, ValueError) as e:
        raise ValidationError("Puffer: ganze Zahl in GiB.") from e
    if not 1 <= gib <= BUFFER_GIB_MAX:
        raise ValidationError(f"Puffer: 1 bis {BUFFER_GIB_MAX} GiB.")
    settings["buffer_gib"] = gib


def _apply_ha_lan(settings, data):
    settings["ha_lan"] = bool(data.get("ha_lan", settings["ha_lan"]))
    allowed = str(data.get("ha_lan_from", settings["ha_lan_from"]) or "").replace(" ", "")
    try:
        lan_networks(allowed)
    except ValueError as e:
        raise ValidationError("HA im LAN, erlaubte Adressen: IPs oder Netze, mit Komma getrennt.") from e
    settings["ha_lan_from"] = allowed


def _validated_mqtt_port(data, settings):
    try:
        port = int(data.get("mqtt_port", settings["mqtt_port"]) or 1883)
    except (TypeError, ValueError) as e:
        raise ValidationError("MQTT-Port: Zahl.") from e
    if not 1 <= port <= 65535:
        raise ValidationError("MQTT-Port: 1 bis 65535.")
    return port


def _apply_mqtt(settings, data):
    host = _validated_host(data.get("mqtt_host", settings["mqtt_host"]), "MQTT-Broker: Hostname oder IP ohne Port.")
    settings["mqtt_host"] = host
    settings["mqtt_port"] = _validated_mqtt_port(data, settings)
    settings["mqtt_user"] = str(data.get("mqtt_user", settings["mqtt_user"]) or "").strip()
    new_password = data.get("mqtt_password")
    if new_password:
        settings["mqtt_password"] = str(new_password)
    if not settings["mqtt_user"] or not host:
        settings["mqtt_password"] = ""
    settings["mqtt_tls"] = bool(data.get("mqtt_tls", settings["mqtt_tls"]))


class Store:
    """Clients und Einstellungen der App, gespeichert als JSON in /data."""

    def __init__(self):
        self.lock = threading.RLock()

    def clients(self):
        """Alle Clients, Felder älterer Versionen bereinigt; der eigene HA-Client steht immer vorne."""
        with self.lock:
            stored = [_without_old_fields(c) for c in util.read_json(CLIENTS_FILE, [])]
        local = next((c for c in stored if c["name"] == LOCAL_HA), None) or local_ha_client()
        return [local] + [c for c in stored if c["name"] != LOCAL_HA]

    def ssh_clients(self):
        """Clients, die per SSH sichern (für authorized_keys)."""
        return [c for c in self.clients() if not is_ha(c)]

    def ha_client_names(self):
        """Namen aller HA-Clients (samt ``homeassistant``)."""
        return [c["name"] for c in self.clients() if is_ha(c)]

    def client_names(self):
        """Alle Clientnamen samt Home Assistant (zum eindeutigen Lesen der Archivnamen)."""
        return sorted({c["name"] for c in self.clients()} | set(RESERVED))

    def ha_client_for_token(self, token):
        """HA-Client (außer ``homeassistant``), dessen Token das ist, sonst None."""
        if not token:
            return None
        wanted = hash_token(token)
        return next((c for c in self.clients() if is_ha(c) and c.get("token_hash")
                     and hmac.compare_digest(c["token_hash"], wanted)), None)

    def new_ha_token(self, name):
        """Neues Token für einen HA-Client erzeugen (das alte gilt danach nicht mehr); liefert es im Klartext."""
        with self.lock:
            client = self.get(name)
            if not client or not is_ha(client):
                raise ValidationError(f"„{name}“ ist kein Home-Assistant-Client.")
            if name == LOCAL_HA:
                raise ValidationError("Das Token des eigenen Home Assistant kommt über die Erkennung und bleibt.")
            token = secrets.token_urlsafe(32)
            self._save([c for c in self.clients() if c["name"] != name] + [{**client, "token_hash": hash_token(token)}])
            return token

    def _save(self, clients):
        local = [c for c in clients if c["name"] == LOCAL_HA]
        others = sorted((c for c in clients if c["name"] != LOCAL_HA), key=lambda x: x["name"])
        util.write_json(CLIENTS_FILE, local + others)
        mirror()

    def get(self, name):
        """Client mit diesem Namen oder None."""
        return next((c for c in self.clients() if c["name"] == name), None)

    def upsert(self, data, original_name=None):
        """Client anlegen (ohne ``original_name``) oder ändern; liefert den gespeicherten Datensatz."""
        with self.lock:
            clients = self.clients()
            existing = self._existing_client(clients, data, original_name)
            client = validate(data, existing)
            if original_name and client["name"] != original_name:
                raise ValidationError("Der Name lässt sich nachträglich nicht ändern (er steckt in den Archivnamen).")
            if not is_ha(client):
                self._ensure_key_unused(clients, client)
            self._save([x for x in clients if x["name"] != client["name"]] + [client])
            return client

    @staticmethod
    def _existing_client(clients, data, original_name):
        if original_name:
            existing = next((c for c in clients if c["name"] == original_name), None)
            if not existing:
                raise ValidationError(f"Client '{original_name}' gibt es nicht.")
            return existing
        name = str(data.get("name", "")).strip()
        if any(x["name"] == name for x in clients):
            raise ValidationError(f"Einen Client „{name}“ gibt es schon. Namen müssen eindeutig sein.")
        return None

    def replace_key(self, name, public_key):
        """Public-Key eines SSH-Clients ersetzen (z. B. neues Gerät); liefert (Client, alter Fingerabdruck).

        Name, Archive, Aufbewahrung und Einstellungen bleiben; der alte Schlüssel gilt danach nicht mehr.
        """
        with self.lock:
            clients = self.clients()
            existing = next((c for c in clients if c["name"] == name), None)
            if not existing:
                raise ValidationError(f"Client '{name}' gibt es nicht.")
            if is_ha(existing):
                raise ValidationError("Ein Home-Assistant-Client hat keinen Schlüssel, sondern ein Token („Neues Token“).")
            new_key = _validated_public_key({"public_key": public_key})
            if _key_body(new_key) == _key_body(existing["public_key"]):
                raise ValidationError("Das ist der bisherige Schlüssel, nichts geändert.")
            client = {**existing, "public_key": new_key}
            self._ensure_key_unused(clients, client)
            self._save([x for x in clients if x["name"] != name] + [client])
            return client, fingerprint(existing["public_key"])

    @staticmethod
    def _ensure_key_unused(clients, client):
        key_body = _key_body(client["public_key"])
        owner = next((x["name"] for x in clients if x["name"] != client["name"] and not is_ha(x)
                      and _key_body(x["public_key"]) == key_body), None)
        if owner:
            raise ValidationError(f"Dieser Public-Key gehört schon zu „{owner}“. Jeder Client braucht einen eigenen Schlüssel.")

    def delete(self, name):
        """Client entfernen (seine Archive bleiben im Repo)."""
        with self.lock:
            clients = self.clients()
            if not any(c["name"] == name for c in clients):
                raise ValidationError(f"Client '{name}' gibt es nicht.")
            if name == LOCAL_HA:
                raise ValidationError("Den Client des eigenen Home Assistant gibt es immer; er lässt sich nicht entfernen.")
            self._save([c for c in clients if c["name"] != name])

    def settings(self):
        """Einstellungen mit Standardwerten für alles, was nie gesetzt wurde."""
        s = dict(DEFAULT_SETTINGS)
        s.update(util.read_json(SETTINGS_FILE, {}))
        if s.get("archive_template") == naming.OLD_DEFAULT:
            s["archive_template"] = naming.DEFAULT_TEMPLATE
        return s

    def set_settings(self, data):
        """Geänderte Einstellungen prüfen und speichern; fehlende Felder bleiben, wie sie sind."""
        with self.lock:
            s = self.settings()
            s["client_host"] = _validated_host(data.get("client_host", s["client_host"]),
                                               "Adresse: Hostname oder IP ohne Port.")
            _apply_archive_template(s, data)
            _apply_check(s, data)
            _apply_buffer_size(s, data)
            _apply_ha_lan(s, data)
            _apply_mqtt(s, data)
            util.write_json(SETTINGS_FILE, s)
            mirror()
            return s


def authorized_keys_line(c):
    """Zeile in authorized_keys: nur der Wächter, optional nur von erlaubten Adressen."""
    opts = f'restrict,command="{SERVE_CMD} --client {c["name"]}"'
    if c.get("allowed_from"):
        opts += f',from="{c["allowed_from"]}"'
    return f"{opts} {c['public_key']}"


def write_authorized_keys(clients, mounted):
    """authorized_keys neu schreiben. Ohne eingehängte Platte: leer, damit
    nie in den Container statt auf die Platte geschrieben wird."""
    lines = [authorized_keys_line(c) for c in clients if not is_ha(c)] if mounted else []
    os.makedirs(os.path.dirname(AUTH_FILE), exist_ok=True)
    tmp = AUTH_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("".join(line + "\n" for line in lines))
    os.chmod(tmp, 0o644)
    os.replace(tmp, AUTH_FILE)
