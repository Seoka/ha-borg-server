# SPDX-License-Identifier: GPL-3.0-or-later
"""Clients und Einstellungen, gespeichert in /data (nicht in den App-Optionen).

/data gehört der App und ist in ihren Home-Assistant-Backups enthalten.

Es gibt fünf Arten von Clients: ``ssh`` (Borg über SSH mit Public-Key),
``ha`` (eine Home-Assistant-Instanz über den Backup-Speicherort, mit Token),
``sync`` (ein Gerät, das seine Dateien per Syncthing in den Eingang schickt, mit
seiner Geräte-ID; siehe ``syncthing`` und ``inbox``), ``shelly`` (eine Shelly im
Heimnetz mit ihrer IP, die App holt ihre Einstellungen selbst; siehe ``shellybackup``)
und ``fritzbox`` (eine FRITZ!Box, die ihre Sicherung per Push-Service-Mail schickt;
siehe ``fritzmail``).
Den HA-Client ``homeassistant`` (das HA, in dem die App läuft) gibt es immer;
sein Token kommt über die Supervisor-Erkennung. Von den Tokens weiterer
HA-Clients und vom Mail-Kennwort der Fritzbox-Clients steht nur der SHA-256-Hash in
``clients.json``.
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

from . import identity, mqttbrokers, naming, shelly, util, vault

CLIENTS_FILE = os.path.join(util.DATA_DIR, "clients.json")
SETTINGS_FILE = os.path.join(util.DATA_DIR, "settings.json")
MQTT_SECRET = "mqtt_passwords.json"
EXPORT_PASSWORDS_SECRET = "fritzbox_passwords.json"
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
KIND_SYNC = "sync"
KIND_SHELLY = "shelly"
KIND_FRITZBOX = "fritzbox"
KINDS = (KIND_SSH, KIND_HA, KIND_SYNC, KIND_SHELLY, KIND_FRITZBOX)
SHELLY_PREFIX = "shelly-"
FRITZBOX_PREFIX = "fritzbox-"
FRITZBOX_PASSWORD_LENGTH = 24
FRITZBOX_PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
SHELLY_ADDRESS_RE = re.compile(r"^(?P<host>[A-Za-z0-9.\-]{1,253})(:(?P<port>[0-9]{1,5}))?$")
TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
LOCAL_HA = "homeassistant"
RESERVED = (LOCAL_HA,)
HIDDEN_FIELDS = ("token_hash", "mail_password_hash")
SSH_ONLY_FIELDS = ("public_key",)
SYNC_DEVICE_ID_RE = re.compile(r"^[A-Z2-7]{7}(-[A-Z2-7]{7}){7}$")
ALLOWED_ANY, ALLOWED_STATIC, ALLOWED_RANGE, ALLOWED_DETECTED = "any", "static", "range", "detected"
ALLOWED_MODES = (ALLOWED_ANY, ALLOWED_STATIC, ALLOWED_RANGE, ALLOWED_DETECTED)
TITLE_MAX = 40
LOCAL_HA_TITLE = "Dieses Home Assistant"
SERVE_CMD = "/usr/local/bin/borgsrv-serve"
MAX_TEMPLATE_HISTORY = 5

DEFAULT_SETTINGS = {
    "client_host": "",
    "archive_template": naming.DEFAULT_TEMPLATE,
    "check": "sun",
    "check_data": False,
    "buffer_gib": 20,
    "shelly_range": "",
}
SHELLY_DEFAULTS = {
    "full_backup_from": "03:30",
    "full_backup_to": "06:30",
    "reboot_allowed": True,
    "reboot_only_when_off": True,
    "reboot_max_watts": 5,
}
SHELLY_MAX_WATTS = 100000
SHELLY_DEFAULT_PORT = 80
LEGACY_LAN_SETTINGS = ("ha_lan", "ha_lan_from")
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


def is_sync(client):
    """Schickt der Client seine Dateien per Syncthing in den Eingang?"""
    return client.get("kind") == KIND_SYNC


def is_shelly(client):
    """Ist der Client eine Shelly im Heimnetz, die die App selbst abfragt?"""
    return client.get("kind") == KIND_SHELLY


def shelly_host_port(client):
    """IP und Port eines Shellys; alte Clients hatten den Port noch in der Adresse."""
    match = SHELLY_ADDRESS_RE.match(str(client.get("address") or ""))
    host = match["host"] if match else client.get("address")
    return host, int(client.get("port") or (match and match["port"]) or SHELLY_DEFAULT_PORT)


def shelly_endpoint(client):
    """Wo die App den Shelly fragt: „IP“ oder, bei anderem Port als 80, „IP:Port“."""
    host, port = shelly_host_port(client)
    return host if port == SHELLY_DEFAULT_PORT else f"{host}:{port}"


def shelly_window(client):
    """Zeitfenster (von, bis) der Vollsicherung einer Shelly."""
    options = shelly_options(client)
    return options["full_backup_from"], options["full_backup_to"]


def shelly_options(client):
    """Uhrzeit und Neustart-Bedingungen einer Shelly, fehlende Felder mit Standardwerten.

    Entweder ``reboot_only_when_off`` (dann zählt die Watt-Grenze nicht) oder höchstens ``reboot_max_watts``
    (None heißt: Strom egal).
    """
    options = dict(SHELLY_DEFAULTS)
    options.update({k: client[k] for k in SHELLY_DEFAULTS if k in client})
    return options


def is_fritzbox(client):
    """Ist der Client eine FRITZ!Box, die ihre Sicherung per Mail schickt?"""
    return client.get("kind") == KIND_FRITZBOX


def is_ssh(client):
    """Sichert der Client selbst mit borg über SSH?"""
    return (client.get("kind") or KIND_SSH) == KIND_SSH


def local_ha_client():
    """Der HA-Client des eigenen Home Assistant, solange er nie geändert wurde."""
    return {**DEFAULT_CLIENT, "name": LOCAL_HA, "kind": KIND_HA, "retention": "alle", "overdue_hours": 0,
            "created_at": None}


def hash_token(token):
    """SHA-256 eines HA-Tokens oder Fritzbox-Kennworts (nur der Hash wird gespeichert)."""
    return hashlib.sha256(token.encode()).hexdigest()


def keep_rules(client):
    """Effektive keep-Regeln eines Clients (leer = App pruned nicht)."""
    preset = client.get("retention", "alle")
    if preset == "custom":
        return {k: int(v) for k, v in (client.get("keep") or {}).items() if k in KEEP_KEYS and int(v) > 0}
    return dict(PRESETS.get(preset) or {})


def _amount(n, rule):
    one, many = KEEP_UNITS[rule]
    return f"{n} {one if n == 1 else many}"


def retention_text(client):
    """Aufbewahrung lesbar, z. B. „7 Tage, 52 Wochen, 4 Jahre“ (leere Regeln fehlen)."""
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


def allowed_mode(client):
    """Wie die erlaubten Adressen gemeint sind: überall, feste Adresse, Adressbereich oder beim ersten Kontakt erkannt."""
    mode = client.get("allowed_mode")
    if mode in ALLOWED_MODES:
        return mode
    allowed = client.get("allowed_from") or ""
    if not allowed:
        return ALLOWED_ANY
    return ALLOWED_RANGE if any(ch in allowed for ch in "/,*") else ALLOWED_STATIC


def _validated_allowed(client, existing):
    mode = client.get("allowed_mode") or allowed_mode(client)
    if mode not in ALLOWED_MODES or (mode == ALLOWED_DETECTED and not is_ha(client)):
        raise ValidationError("Erlaubt von: überall, feste Adresse, Adressbereich oder erkannt.")
    allowed = str(client.get("allowed_from") or "").replace(" ", "")
    if mode == ALLOWED_ANY:
        return mode, ""
    if mode == ALLOWED_DETECTED:
        kept = existing and allowed_mode(existing) == ALLOWED_DETECTED and not client.get("redetect")
        return mode, (existing.get("allowed_from") or "") if kept else ""
    if mode == ALLOWED_STATIC:
        return mode, _validated_single_address(allowed)
    return mode, _validated_range(allowed, client)


def _validated_single_address(allowed):
    try:
        return str(ipaddress.ip_address(allowed))
    except ValueError as e:
        raise ValidationError("Feste Adresse: eine IP, z. B. 192.168.1.20.") from e


def _validated_range(allowed, client):
    if not allowed:
        raise ValidationError("Adressbereich: z. B. 192.168.1.0/24 (mehrere mit Komma).")
    if is_ssh(client) and FROM_RE.match(allowed):
        return allowed
    try:
        lan_networks(allowed)
    except ValueError as e:
        raise ValidationError("Adressbereich: IPs oder Netze, z. B. 192.168.1.0/24, mit Komma getrennt.") from e
    return allowed


def _validated_title(client):
    title = " ".join(str(client.get("title") or "").split())
    if len(title) > TITLE_MAX:
        raise ValidationError(f"Anzeigename: höchstens {TITLE_MAX} Zeichen.")
    return title


def display_name(client):
    """Name für die Anzeige: frei gewählter Anzeigename, sonst der technische Name."""
    if client.get("title"):
        return client["title"]
    return LOCAL_HA_TITLE if client.get("name") == LOCAL_HA else client.get("name", "")


def _validated_kind(data, existing):
    if existing:
        return existing.get("kind") or KIND_SSH
    kind = data.get("kind") or KIND_SSH
    if kind not in KINDS:
        raise ValidationError("Unbekannte Art von Client.")
    return kind


def _validate_ha(client, existing):
    client = {k: v for k, v in client.items() if k not in SSH_ONLY_FIELDS}
    client["name"] = _validated_name(client, existing)
    client["kind"] = KIND_HA
    _apply_common(client, existing)
    if existing and existing.get("token_hash"):
        client["token_hash"] = existing["token_hash"]
    client.setdefault("created_at", util.iso(util.now()))
    return client


def _validate_sync(client, existing):
    client = {k: v for k, v in client.items() if k not in SSH_ONLY_FIELDS}
    client["name"] = _validated_name(client, existing)
    client["kind"] = KIND_SYNC
    client["device_id"] = _validated_device_id(client.get("device_id"))
    _apply_common(client, existing)
    client.setdefault("created_at", util.iso(util.now()))
    return client


def _validate_shelly(client, existing):
    client = {k: v for k, v in client.items() if k not in SSH_ONLY_FIELDS}
    if not existing and not str(client.get("name", "")).startswith(SHELLY_PREFIX):
        client["name"] = SHELLY_PREFIX + str(client.get("name", "")).strip()
    client["name"] = _validated_name(client, existing)
    client["kind"] = KIND_SHELLY
    client["address"], client["port"] = _validated_shelly_address(client.get("address"), client.get("port"))
    for field in ("full_backup_from", "full_backup_to"):
        client[field] = _validated_time(client.get(field) or SHELLY_DEFAULTS[field])
    if client["full_backup_from"] == client["full_backup_to"]:
        raise ValidationError("Zeitfenster: „von“ und „bis“ dürfen nicht gleich sein.")
    client["reboot_allowed"] = client.get("reboot_allowed") is not False
    client["reboot_only_when_off"] = client.get("reboot_only_when_off") is not False
    client["reboot_max_watts"] = _validated_watts(client.get("reboot_max_watts", SHELLY_DEFAULTS["reboot_max_watts"]))
    _apply_common(client, existing)
    client.setdefault("created_at", util.iso(util.now()))
    return client


def _validate_fritzbox(client, existing):
    client = {k: v for k, v in client.items() if k not in SSH_ONLY_FIELDS}
    if not existing and not str(client.get("name", "")).startswith(FRITZBOX_PREFIX):
        client["name"] = FRITZBOX_PREFIX + str(client.get("name", "")).strip()
    client["name"] = _validated_name(client, existing)
    client["kind"] = KIND_FRITZBOX
    _apply_common(client, existing)
    if existing and existing.get("mail_password_hash"):
        client["mail_password_hash"] = existing["mail_password_hash"]
    client["store_decrypted"] = bool(client.get("store_decrypted"))
    client.pop("export_password", None)
    client.setdefault("created_at", util.iso(util.now()))
    return client


def new_mail_password():
    """Zufälliges Kennwort für den Push-Service einer Fritzbox (ohne leicht verwechselbare Zeichen)."""
    return "".join(secrets.choice(FRITZBOX_PASSWORD_ALPHABET) for _ in range(FRITZBOX_PASSWORD_LENGTH))


def _validated_time(value):
    at = str(value or "").strip()
    if not TIME_RE.match(at):
        raise ValidationError("Zeitfenster: Uhrzeiten als HH:MM, z. B. 03:30.")
    return at


def _validated_watts(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        watts = float(str(value).replace(",", "."))
    except ValueError as e:
        raise ValidationError("Höchstens Watt: eine Zahl, z. B. 5, oder leer für egal.") from e
    if not 0 <= watts <= SHELLY_MAX_WATTS:
        raise ValidationError(f"Höchstens Watt: 0 bis {SHELLY_MAX_WATTS}.")
    return int(watts) if watts.is_integer() else watts


def _validated_shelly_address(value, port):
    match = SHELLY_ADDRESS_RE.match(str(value or "").strip())
    if not match:
        raise ValidationError("Adresse des Shellys: IP (z. B. 192.168.178.70), ohne http:// und ohne Port.")
    port_text = str(port if port not in (None, "") else match["port"] or SHELLY_DEFAULT_PORT).strip()
    if not port_text.isdigit() or not 0 < int(port_text) < 65536:
        raise ValidationError("Port des Shellys: 1 bis 65535, normalerweise 80.")
    return match["host"], int(port_text)


def _validated_device_id(value):
    device_id = str(value or "").strip()
    if device_id and not SYNC_DEVICE_ID_RE.match(device_id):
        raise ValidationError("Geräte-ID: wie in Syncthing angezeigt (8 Gruppen zu je 7 Zeichen).")
    return device_id


def _apply_common(client, existing):
    if client.get("retention") not in PRESETS:
        raise ValidationError("Unbekannte Aufbewahrung.")
    client["keep"] = _validated_keep(client)
    client["keep_within"] = _validated_keep_within(client)
    if client["retention"] == "custom" and not client["keep"] and not client["keep_within"]:
        raise ValidationError("Eigene Aufbewahrung braucht mindestens eine Regel (sonst würde alles gelöscht).")
    client["overdue_hours"] = _validated_overdue_hours(client)
    client["allowed_mode"], client["allowed_from"] = _validated_allowed(client, existing)
    client.pop("redetect", None)
    client["title"] = _validated_title(client)


def validate(data, existing=None):
    """Eingaben prüfen und einen vollständigen Client-Datensatz zurückgeben."""
    kind = _validated_kind(data, existing)
    client = dict(DEFAULT_CLIENT)
    if existing:
        client.update(existing)
    client.update({k: v for k, v in data.items() if v is not None and k not in HIDDEN_FIELDS})
    client = _without_old_fields(client)
    if kind == KIND_HA:
        return _validate_ha(client, existing)
    if kind == KIND_SYNC:
        return _validate_sync(client, existing)
    if kind == KIND_SHELLY:
        return _validate_shelly(client, existing)
    if kind == KIND_FRITZBOX:
        return _validate_fritzbox(client, existing)
    client.pop("kind", None)

    client["name"] = _validated_name(client, existing)
    client["public_key"] = _validated_public_key(client)
    _apply_common(client, existing)
    client.setdefault("created_at", util.iso(util.now()))
    client["key_since"] = _key_since(client, existing)
    return client


def _key_since(client, existing):
    if existing and existing.get("public_key") and _key_body(existing["public_key"]) == _key_body(client["public_key"]):
        return existing.get("key_since") or existing.get("created_at") or client["created_at"]
    return util.iso(util.now())


def public_view(c):
    """Client für die Oberfläche (ohne Token- und Kennwort-Hash)."""
    v = {k: val for k, val in c.items() if k not in HIDDEN_FIELDS}
    v["kind"] = c.get("kind") or KIND_SSH
    if is_ha(c):
        v["local"] = c["name"] == LOCAL_HA
        v["has_token"] = v["local"] or bool(c.get("token_hash"))
    elif is_sync(c):
        v["device_id"] = c.get("device_id") or ""
    elif is_shelly(c):
        v.update(shelly_options(c))
        v["address"], v["port"] = shelly_host_port(c)
        v["endpoint"] = shelly_endpoint(c)
    elif is_fritzbox(c):
        v["has_password"] = bool(c.get("mail_password_hash"))
        v["export_password_set"] = bool(export_password(c["name"]))
    else:
        v["fingerprint"] = fingerprint(c["public_key"])
        v["key_since"] = c.get("key_since") or c.get("created_at")
    v["keep_effective"] = keep_rules(c)
    v["allowed_mode"] = allowed_mode(c)
    v["display_name"] = display_name(c)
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
    """Einstellungen für die Oberfläche: MQTT-Passwörter verlassen die App nicht."""
    return {**s, "mqtt_brokers": mqttbrokers.public_view(s["mqtt_brokers"])}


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


def _apply_shelly(settings, data):
    settings.pop("shelly_time", None)
    address_range = str(data.get("shelly_range", settings["shelly_range"]) or "").strip()
    try:
        shelly.addresses_in_range(address_range)
    except ValueError as e:
        raise ValidationError(str(e)) from e
    settings["shelly_range"] = address_range


def _apply_mqtt_brokers(settings, data):
    if "mqtt_brokers" not in data:
        return
    try:
        settings["mqtt_brokers"] = mqttbrokers.validate(data["mqtt_brokers"], settings["mqtt_brokers"])
    except mqttbrokers.BrokerError as e:
        raise ValidationError(str(e)) from e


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

    def remote_ha_clients(self):
        """HA-Clients auf anderen Geräten (alle außer ``homeassistant``)."""
        return [c for c in self.clients() if is_ha(c) and c["name"] != LOCAL_HA]

    def remember_address(self, name, address):
        """Erkannte Adresse eines HA-Clients festhalten (Modus „erkannt“, beim ersten Kontakt)."""
        with self.lock:
            client = self.get(name)
            if not client or allowed_mode(client) != ALLOWED_DETECTED or client.get("allowed_from"):
                return False
            self._save([{**c, "allowed_from": address} if c["name"] == name else c for c in self.clients()])
            return True

    def migrate_lan_settings(self):
        """Bis 0.5.9: „Andere Home Assistants“ mit globalem Adressfilter; der Filter geht an die HA-Clients ohne eigenen."""
        with self.lock:
            stored = util.read_json(SETTINGS_FILE, {})
            if not any(k in stored for k in LEGACY_LAN_SETTINGS):
                return []
            legacy_from = str(stored.get("ha_lan_from") or "").replace(" ", "")
            moved = []
            if legacy_from:
                clients = self.clients()
                for c in clients:
                    if is_ha(c) and c["name"] != LOCAL_HA and not c.get("allowed_from"):
                        c.update(allowed_from=legacy_from, allowed_mode=ALLOWED_RANGE)
                        moved.append(c["name"])
                self._save(clients)
            _write_settings({k: v for k, v in stored.items() if k not in LEGACY_LAN_SETTINGS})
            return moved

    def has_name_or_key(self, name, public_key):
        """Gibt es schon einen Client mit diesem Namen oder einen SSH-Client mit diesem Public-Key?"""
        if self.get(name):
            return True
        key = " ".join(str(public_key or "").split())
        if not _is_valid_public_key(key):
            return False
        return any(_key_body(c["public_key"]) == _key_body(key) for c in self.ssh_clients())

    def ssh_clients(self):
        """Clients, die per SSH sichern (für authorized_keys)."""
        return [c for c in self.clients() if is_ssh(c)]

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

    def new_mail_password(self, name):
        """Neues Kennwort für einen Fritzbox-Client (das alte gilt danach nicht mehr); liefert es im Klartext."""
        with self.lock:
            client = self.get(name)
            if not client or not is_fritzbox(client):
                raise ValidationError(f"„{name}“ ist kein Fritzbox-Client.")
            password = new_mail_password()
            self._save([c for c in self.clients() if c["name"] != name]
                       + [{**client, "mail_password_hash": hash_token(password)}])
            return password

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
            if is_ssh(client):
                self._ensure_key_unused(clients, client)
            if is_sync(client):
                self._ensure_device_unused(clients, client)
            if is_shelly(client):
                self._ensure_address_unused(clients, client)
            if is_fritzbox(client):
                _remember_export_password(client["name"], data.get("export_password"))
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
            if is_sync(existing):
                raise ValidationError("Ein Syncthing-Client hat keinen SSH-Schlüssel, sondern eine Geräte-ID.")
            if not is_ssh(existing):
                raise ValidationError("Nur Clients mit SSH haben einen Schlüssel.")
            new_key = _validated_public_key({"public_key": public_key})
            if _key_body(new_key) == _key_body(existing["public_key"]):
                raise ValidationError("Das ist der bisherige Schlüssel, nichts geändert.")
            client = {**existing, "public_key": new_key, "key_since": util.iso(util.now())}
            self._ensure_key_unused(clients, client)
            self._save([x for x in clients if x["name"] != name] + [client])
            return client, fingerprint(existing["public_key"])

    @staticmethod
    def _ensure_key_unused(clients, client):
        key_body = _key_body(client["public_key"])
        owner = next((x["name"] for x in clients if x["name"] != client["name"] and is_ssh(x)
                      and _key_body(x["public_key"]) == key_body), None)
        if owner:
            raise ValidationError(f"Dieser Public-Key gehört schon zu „{owner}“. Jeder Client braucht einen eigenen Schlüssel.")

    @staticmethod
    def _ensure_device_unused(clients, client):
        owner = next((x["name"] for x in clients if x["name"] != client["name"] and is_sync(x)
                      and client["device_id"] and x.get("device_id") == client["device_id"]), None)
        if owner:
            raise ValidationError(f"Dieses Gerät gehört schon zu „{owner}“.")

    @staticmethod
    def _ensure_address_unused(clients, client):
        owner = next((x["name"] for x in clients if x["name"] != client["name"] and is_shelly(x)
                      and shelly_endpoint(x) == shelly_endpoint(client)), None)
        if owner:
            raise ValidationError(f"Diese Adresse gehört schon zu „{owner}“.")

    def shelly_addresses(self):
        """Adresse (wie ``shelly_endpoint``) -> Client-Name aller Shelly-Clients."""
        return {shelly_endpoint(c): c["name"] for c in self.clients() if is_shelly(c)}

    def sync_clients(self):
        """Clients, die per Syncthing in den Eingang schicken."""
        return [c for c in self.clients() if is_sync(c)]

    def pair_device(self, name, device_id):
        """Gerät (Syncthing-Geräte-ID, leer = keins) einem Syncthing-Client zuordnen; liefert den Client."""
        with self.lock:
            client = self.get(name)
            if not client or not is_sync(client):
                raise ValidationError(f"„{name}“ ist kein Syncthing-Client.")
            return self.upsert({**client, "device_id": device_id}, original_name=name)

    def delete(self, name):
        """Client entfernen (seine Archive bleiben im Repo)."""
        with self.lock:
            clients = self.clients()
            if not any(c["name"] == name for c in clients):
                raise ValidationError(f"Client '{name}' gibt es nicht.")
            if name == LOCAL_HA:
                raise ValidationError("Den Client des eigenen Home Assistant gibt es immer; er lässt sich nicht entfernen.")
            if any(c["name"] == name and is_fritzbox(c) for c in clients):
                _remember_export_password(name, "-")
            self._save([c for c in clients if c["name"] != name])

    def settings(self):
        """Einstellungen mit Standardwerten für alles, was nie gesetzt wurde."""
        s = dict(DEFAULT_SETTINGS)
        s.update(util.read_json(SETTINGS_FILE, {}))
        if s.get("archive_template") == naming.OLD_DEFAULT:
            s["archive_template"] = naming.DEFAULT_TEMPLATE
        return _with_mqtt_passwords(mqttbrokers.migrate(s))

    def move_secrets_to_vault(self):
        """Bis 0.5.12 standen MQTT-Passwörter in settings.json; sie wandern in den Tresor. Ergebnis: verschoben?"""
        with self.lock:
            stored = util.read_json(SETTINGS_FILE, {})
            brokers = stored.get("mqtt_brokers") or []
            if not stored.get("mqtt_password") and not any(b.get(mqttbrokers.SECRET) for b in brokers):
                return False
            _write_settings(self.settings())
            mirror()
            return True

    def set_settings(self, data):
        """Geänderte Einstellungen prüfen und speichern; fehlende Felder bleiben, wie sie sind."""
        with self.lock:
            s = self.settings()
            s["client_host"] = _validated_host(data.get("client_host", s["client_host"]),
                                               "Adresse: Hostname oder IP ohne Port.")
            _apply_archive_template(s, data)
            _apply_check(s, data)
            _apply_buffer_size(s, data)
            _apply_shelly(s, data)
            _apply_mqtt_brokers(s, data)
            _write_settings(s)
            mirror()
            return s


def export_password(name):
    """Kennwort der Sicherungsdateien einer Fritzbox (aus dem Tresor) oder ""."""
    return vault.read_json(EXPORT_PASSWORDS_SECRET, {}).get(name, "")


def _remember_export_password(name, password):
    passwords = vault.read_json(EXPORT_PASSWORDS_SECRET, {})
    password = str(password or "")
    if password == "-":
        if passwords.pop(name, None) is None:
            return
    elif not password or passwords.get(name) == password:
        return
    else:
        if len(password) > 128 or any(ord(ch) < 32 for ch in password):
            raise ValidationError("Kennwort der Sicherungsdatei: höchstens 128 Zeichen, keine Steuerzeichen.")
        passwords[name] = password
    vault.write_json(EXPORT_PASSWORDS_SECRET, passwords)


def _with_mqtt_passwords(settings):
    passwords = vault.read_json(MQTT_SECRET, {})
    for broker in settings.get("mqtt_brokers") or []:
        if broker.get("source") == mqttbrokers.SOURCE_OWN and not broker.get(mqttbrokers.SECRET):
            broker[mqttbrokers.SECRET] = passwords.get(broker["id"], "") if broker.get("user") else ""
    return settings


def _write_settings(settings):
    brokers = settings.get("mqtt_brokers")
    if brokers is not None:
        passwords = {b["id"]: b[mqttbrokers.SECRET] for b in brokers if b.get(mqttbrokers.SECRET)}
        if passwords != vault.read_json(MQTT_SECRET, {}):
            vault.write_json(MQTT_SECRET, passwords)
        settings = {**settings, "mqtt_brokers": [{k: v for k, v in b.items() if k != mqttbrokers.SECRET}
                                                 for b in brokers]}
    util.write_json(SETTINGS_FILE, settings)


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
