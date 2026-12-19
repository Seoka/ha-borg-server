# SPDX-License-Identifier: GPL-3.0-or-later
"""Clients und Einstellungen, gespeichert in /data (nicht in den App-Optionen).

/data gehört der App und ist in ihren Home-Assistant-Backups enthalten.

Jeder Client hat eine Art (``kind``); was eine Art ausmacht (eigene Felder, Prüfungen, Einrichtung),
steht in ihrem Plugin unter ``sources``. Hier steht nur, was für alle Clients gilt: Name, Anzeigename,
Aufbewahrung, „überfällig“ und erlaubte Adressen. Geheimnisse einer Art (Token, Kennwörter) stehen nur
als SHA-256-Hash in ``clients.json``.
"""

import hashlib
import ipaddress
import os
import re
import threading

from . import core, identity, mqttbrokers, naming, sources, util, vault
from .i18n import tr, tr_later, tr_plural

CLIENTS_FILE = os.path.join(util.DATA_DIR, "clients.json")
SETTINGS_FILE = os.path.join(util.DATA_DIR, "settings.json")
MQTT_SECRET = "mqtt_passwords.json"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
WITHIN_RE = re.compile(r"^[0-9]+[Hdwmy]$")
HOST_RE = re.compile(r"^[A-Za-z0-9.:\-\[\]]{1,253}$")
CHECK_VALUES = ("never", "daily", "mon", "tue", "wed", "thu", "fri", "sat", "sun")
KEEP_KEYS = ("hourly", "daily", "weekly", "monthly", "yearly")
KEEP_UNITS = {"hourly": (tr_later("{n} Stunde"), tr_later("{n} Stunden")),
              "daily": (tr_later("{n} Tag"), tr_later("{n} Tage")),
              "weekly": (tr_later("{n} Woche"), tr_later("{n} Wochen")),
              "monthly": (tr_later("{n} Monat"), tr_later("{n} Monate")),
              "yearly": (tr_later("{n} Jahr"), tr_later("{n} Jahre"))}
WITHIN_UNITS = {"H": "hourly", "d": "daily", "w": "weekly", "m": "monthly", "y": "yearly"}
PRESET_LABELS = {"standard": tr_later("Standard"), "lang": tr_later("Lang"), "alle": tr_later("Alles behalten"),
                 "custom": tr_later("Eigene Regeln")}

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
ALLOWED_ANY, ALLOWED_STATIC, ALLOWED_RANGE, ALLOWED_DETECTED = "any", "static", "range", "detected"
ALLOWED_MODES = (ALLOWED_ANY, ALLOWED_STATIC, ALLOWED_RANGE, ALLOWED_DETECTED)
TITLE_MAX = 40
MAX_TEMPLATE_HISTORY = 5

DEFAULT_SETTINGS = {
    "client_host": "",
    "archive_template": naming.DEFAULT_TEMPLATE,
    "check": "sun",
    "check_data": False,
    "buffer_gib": 20,
}
BUFFER_GIB_MAX = 2000
LAYOUT_LISTS = ("groups", "order", "collapsed")
LAYOUT_MAX_ENTRIES = 500


ValidationError = core.ValidationError


def source_class_for(client):
    """Plugin-Klasse eines Clients (siehe ``sources``)."""
    return sources.class_for(client)


def reserved_names():
    """Namen, die es immer gibt oder die keiner neu bekommen darf (z. B. ``homeassistant``)."""
    return tuple(name for cls in sources.CLASSES for name in cls.reserved_names())


def builtin_clients():
    """Clients, die es immer gibt, auch wenn sie nie gespeichert wurden."""
    return [client for cls in sources.CLASSES for client in cls.builtin_clients()]


def hidden_fields():
    """Felder, die nie in Oberfläche oder API gehen (Hashes von Token und Kennwörtern)."""
    return tuple(field for cls in sources.CLASSES for field in cls.hidden_fields)


def hash_token(token):
    """SHA-256 eines Tokens oder Kennworts (nur der Hash wird gespeichert)."""
    return hashlib.sha256(token.encode()).hexdigest()


def keep_rules(client):
    """Effektive keep-Regeln eines Clients (leer = App pruned nicht)."""
    preset = client.get("retention", "alle")
    if preset == "custom":
        return {k: int(v) for k, v in (client.get("keep") or {}).items() if k in KEEP_KEYS and int(v) > 0}
    return dict(PRESETS.get(preset) or {})


def _amount(n, rule):
    one, many = KEEP_UNITS[rule]
    return tr_plural(one, many, n, n=n)


def retention_text(client):
    """Aufbewahrung lesbar, z. B. „7 Tage, 52 Wochen, 4 Jahre“ (leere Regeln fehlen)."""
    rules = keep_rules(client)
    within = client.get("keep_within") or ""
    parts = [tr("alles der letzten {amount}", amount=_amount(int(within[:-1]), WITHIN_UNITS[within[-1]]))] if within else []
    parts += [_amount(rules[r], r) for r in KEEP_KEYS if rules.get(r)]
    preset = client.get("retention", "alle")
    if preset in ("custom", "alle") and parts:
        return ", ".join(parts)
    label = tr(PRESET_LABELS[preset]) if preset in PRESET_LABELS else preset
    return f"{label}: {', '.join(parts)}" if parts else label


def _without_old_fields(client):
    current = {k: v for k, v in client.items() if k not in FIELDS_REMOVED_IN_0_4_7}
    if current.get("retention") == RETENTION_BEFORE_0_4_7:
        current["retention"] = "alle"
    return current


def _validated_name(client, existing):
    name = str(client.get("name", "")).strip()
    if name in reserved_names() and not existing:
        raise ValidationError(tr("Der Name „{name}“ ist für die Backups von Home Assistant reserviert.", name=name))
    if not NAME_RE.match(name):
        raise ValidationError(tr("Name: nur a–z, 0–9, - und _, beginnt mit Buchstabe/Ziffer, max. 32 Zeichen."))
    return name


def _validated_keep(client):
    keep = {}
    for rule in KEEP_KEYS:
        value = (client.get("keep") or {}).get(rule)
        if value in (None, ""):
            continue
        try:
            value = int(value)
        except (TypeError, ValueError) as e:
            raise ValidationError(tr("keep_{rule} muss eine Zahl sein.", rule=rule)) from e
        if value < 0:
            raise ValidationError(tr("keep_{rule} darf nicht negativ sein.", rule=rule))
        if value:
            keep[rule] = value
    return keep


def _validated_keep_within(client):
    within = str(client.get("keep_within") or "").strip()
    if within and not WITHIN_RE.match(within):
        raise ValidationError(tr("„Alles behalten jünger als“: z. B. 7d, 48H, 3m, 1y."))
    return within


def _validated_overdue_hours(client):
    try:
        hours = int(client.get("overdue_hours") or 0)
    except (TypeError, ValueError) as e:
        raise ValidationError(tr("Überfällig nach: Stunden als Zahl.")) from e
    if not 0 <= hours <= 24 * 90:
        raise ValidationError(tr("Überfällig nach: 0 bis 2160 Stunden."))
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


def _validated_allowed(client, existing, source):
    mode = client.get("allowed_mode") or allowed_mode(client)
    if mode not in ALLOWED_MODES or (mode == ALLOWED_DETECTED and not source.detects_address):
        raise ValidationError(tr("Erlaubt von: überall, feste Adresse, Adressbereich oder erkannt."))
    allowed = str(client.get("allowed_from") or "").replace(" ", "")
    if mode == ALLOWED_ANY:
        return mode, ""
    if mode == ALLOWED_DETECTED:
        kept = existing and allowed_mode(existing) == ALLOWED_DETECTED and not client.get("redetect")
        return mode, (existing.get("allowed_from") or "") if kept else ""
    if mode == ALLOWED_STATIC:
        return mode, _validated_single_address(allowed)
    return mode, _validated_range(allowed, source)


def _validated_single_address(allowed):
    try:
        return str(ipaddress.ip_address(allowed))
    except ValueError as e:
        raise ValidationError(tr("Feste Adresse: eine IP, z. B. 192.168.1.20.")) from e


def _validated_range(allowed, source):
    if not allowed:
        raise ValidationError(tr("Adressbereich: z. B. 192.168.1.0/24 (mehrere mit Komma)."))
    if source.allows_range(allowed):
        return allowed
    try:
        lan_networks(allowed)
    except ValueError as e:
        raise ValidationError(tr("Adressbereich: IPs oder Netze, z. B. 192.168.1.0/24, mit Komma getrennt.")) from e
    return allowed


def _validated_title(client):
    title = " ".join(str(client.get("title") or "").split())
    if len(title) > TITLE_MAX:
        raise ValidationError(tr("Anzeigename: höchstens {title_max} Zeichen.", title_max=TITLE_MAX))
    return title


def display_name(client):
    """Name für die Anzeige: frei gewählter Anzeigename, sonst der technische Name."""
    if client.get("title"):
        return client["title"]
    return source_class_for(client).display_title(client) or client.get("name", "")


def _validated_kind(data, existing):
    if existing:
        return sources.kind_of(existing)
    kind = data.get("kind") or sources.DEFAULT.kind
    if kind not in sources.KINDS:
        raise ValidationError(tr("Unbekannte Art von Client."))
    return kind


def _apply_common(client, existing, source):
    if client.get("retention") not in PRESETS:
        raise ValidationError(tr("Unbekannte Aufbewahrung."))
    client["keep"] = _validated_keep(client)
    client["keep_within"] = _validated_keep_within(client)
    if client["retention"] == "custom" and not client["keep"] and not client["keep_within"]:
        raise ValidationError(tr("Eigene Aufbewahrung braucht mindestens eine Regel (sonst würde alles gelöscht)."))
    client["overdue_hours"] = _validated_overdue_hours(client)
    client["allowed_mode"], client["allowed_from"] = _validated_allowed(client, existing, source)
    client.pop("redetect", None)
    client["title"] = _validated_title(client)


def _with_prefix(client, source, existing):
    name = str(client.get("name", "")).strip()
    if source.name_prefix and not existing and not name.startswith(source.name_prefix):
        return source.name_prefix + name
    return client.get("name", "")


def validate(data, existing=None):
    """Eingaben prüfen und einen vollständigen Client-Datensatz zurückgeben."""
    source = sources.source_class(_validated_kind(data, existing))
    client = dict(DEFAULT_CLIENT)
    if existing:
        client.update(existing)
    client.update({k: v for k, v in data.items() if v is not None and k not in hidden_fields()})
    client = {k: v for k, v in _without_old_fields(client).items() if k not in source.foreign_fields}
    client["name"] = _validated_name({"name": _with_prefix(client, source, existing)}, existing)
    if source.stores_kind:
        client["kind"] = source.kind
    else:
        client.pop("kind", None)
    client = source.validate(client, existing)
    _apply_common(client, existing, source)
    client.setdefault("created_at", util.iso(util.now()))
    return client


def public_view(c):
    """Client für die Oberfläche (ohne Hashes von Token und Kennwörtern)."""
    source = source_class_for(c)
    v = {k: val for k, val in c.items() if k not in hidden_fields()}
    v["kind"] = source.kind
    v.update(source.public_fields(c))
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
        raise ValidationError(tr("Unbekannter Prüftag."))
    settings["check"] = check
    settings["check_data"] = bool(data.get("check_data", settings["check_data"]))


def _apply_buffer_size(settings, data):
    try:
        gib = int(data.get("buffer_gib", settings["buffer_gib"]))
    except (TypeError, ValueError) as e:
        raise ValidationError(tr("Puffer: ganze Zahl in GiB.")) from e
    if not 1 <= gib <= BUFFER_GIB_MAX:
        raise ValidationError(tr("Puffer: 1 bis {buffer_gib_max} GiB.", buffer_gib_max=BUFFER_GIB_MAX))
    settings["buffer_gib"] = gib


def _apply_mqtt_brokers(settings, data):
    if "mqtt_brokers" not in data:
        return
    try:
        settings["mqtt_brokers"] = mqttbrokers.validate(data["mqtt_brokers"], settings["mqtt_brokers"])
    except mqttbrokers.BrokerError as e:
        raise ValidationError(str(e)) from e


def overview_layout(settings, clients):
    """Gruppen-Reihenfolge, Client-Reihenfolge und eingeklappte Gruppen der Übersicht, bereinigt um Unbekanntes."""
    stored = settings.get("overview_layout") or {}
    known = {"groups": set(sources.KINDS), "order": {c["name"] for c in clients}, "collapsed": set(sources.KINDS)}
    return {key: _known_unique(stored.get(key), known[key]) for key in LAYOUT_LISTS}


def _known_unique(values, known):
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(v for v in values if isinstance(v, str) and v in known))


def _validated_layout(data, current):
    if not isinstance(data, dict):
        raise ValidationError(tr("Reihenfolge der Übersicht: ungültige Angabe."))
    layout = dict(current)
    for key in LAYOUT_LISTS:
        if key not in data:
            continue
        values = data[key]
        if not isinstance(values, list) or len(values) > LAYOUT_MAX_ENTRIES \
                or not all(isinstance(v, str) for v in values):
            raise ValidationError(tr("Reihenfolge der Übersicht: ungültige Angabe."))
        layout[key] = values
    return layout


class Store:
    """Clients und Einstellungen der App, gespeichert als JSON in /data."""

    def __init__(self):
        self.lock = threading.RLock()

    def clients(self):
        """Alle Clients, Felder älterer Versionen bereinigt; Clients, die es immer gibt, stehen vorne."""
        with self.lock:
            stored = [_without_old_fields(c) for c in util.read_json(CLIENTS_FILE, [])]
        builtin = [next((c for c in stored if c["name"] == b["name"]), b) for b in builtin_clients()]
        names = {c["name"] for c in builtin}
        return builtin + [c for c in stored if c["name"] not in names]

    def client_names(self):
        """Alle Clientnamen samt reservierter Namen (zum eindeutigen Lesen der Archivnamen)."""
        return sorted({c["name"] for c in self.clients()} | set(reserved_names()))

    def _save(self, clients):
        builtin = [b["name"] for b in builtin_clients()]
        first = [c for name in builtin for c in clients if c["name"] == name]
        others = sorted((c for c in clients if c["name"] not in builtin), key=lambda x: x["name"])
        util.write_json(CLIENTS_FILE, first + others)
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
                raise ValidationError(tr("Der Name lässt sich nachträglich nicht ändern (er steckt in den Archivnamen)."))
            source = source_class_for(client)
            source.check_conflicts(client, [x for x in clients if x["name"] != client["name"]])
            source.on_saving(client, data)
            self._save([x for x in clients if x["name"] != client["name"]] + [client])
            return client

    def modify(self, name, change, kind=None, check=None):
        """Client ``name`` (nur dieser Art, wenn angegeben) durch ``change(client)`` ersetzen.

        ``change`` liefert den neuen Datensatz oder None (dann bleibt alles, wie es ist); ``check(client, andere)``
        darf vorher noch einen Fehler werfen. Ergebnis: der gespeicherte Client oder None.
        """
        with self.lock:
            clients = self.clients()
            client = next((c for c in clients if c["name"] == name), None)
            if not client or (kind and sources.kind_of(client) != kind):
                return None
            changed = change(dict(client))
            if changed is None:
                return None
            others = [c for c in clients if c["name"] != name]
            if check:
                check(changed, others)
            self._save(others + [changed])
            return changed

    @staticmethod
    def _existing_client(clients, data, original_name):
        if original_name:
            existing = next((c for c in clients if c["name"] == original_name), None)
            if not existing:
                raise ValidationError(tr("Client '{original_name}' gibt es nicht.", original_name=original_name))
            return existing
        name = str(data.get("name", "")).strip()
        if any(x["name"] == name for x in clients):
            raise ValidationError(tr("Einen Client „{name}“ gibt es schon. Namen müssen eindeutig sein.", name=name))
        return None

    def delete(self, name):
        """Client entfernen (seine Archive bleiben im Repo)."""
        with self.lock:
            clients = self.clients()
            client = next((c for c in clients if c["name"] == name), None)
            if not client:
                raise ValidationError(tr("Client '{name}' gibt es nicht.", name=name))
            if name in {b["name"] for b in builtin_clients()}:
                raise ValidationError(tr("Den Client des eigenen Home Assistant gibt es immer; er lässt sich nicht entfernen."))
            source_class_for(client).on_removing(client)
            self._save([c for c in clients if c["name"] != name])

    def settings(self):
        """Einstellungen mit Standardwerten für alles, was nie gesetzt wurde."""
        s = dict(DEFAULT_SETTINGS)
        for cls in sources.CLASSES:
            s.update(cls.settings_defaults)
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

    def take_settings(self, keys):
        """Einstellungen ``keys`` aus settings.json entfernen (Migration); liefert ihre bisherigen Werte."""
        with self.lock:
            stored = util.read_json(SETTINGS_FILE, {})
            taken = {k: stored[k] for k in keys if k in stored}
            if taken:
                _write_settings({k: v for k, v in stored.items() if k not in keys})
            return taken

    def overview_layout(self):
        """Wie die Übersicht Clients gruppiert, ordnet und einklappt (siehe ``overview_layout``)."""
        return overview_layout(self.settings(), self.clients())

    def set_overview_layout(self, data):
        """Reihenfolge bzw. eingeklappte Gruppen der Übersicht ändern; fehlende Listen bleiben, wie sie sind."""
        with self.lock:
            s = self.settings()
            clients = self.clients()
            s["overview_layout"] = overview_layout({"overview_layout": _validated_layout(data, overview_layout(s, clients))},
                                                   clients)
            _write_settings(s)
            mirror()
            return s["overview_layout"]

    def set_settings(self, data):
        """Geänderte Einstellungen prüfen und speichern; fehlende Felder bleiben, wie sie sind."""
        with self.lock:
            s = self.settings()
            s["client_host"] = _validated_host(data.get("client_host", s["client_host"]),
                                               tr("Adresse: Hostname oder IP ohne Port."))
            _apply_archive_template(s, data)
            _apply_check(s, data)
            _apply_buffer_size(s, data)
            for cls in sources.CLASSES:
                cls.validate_settings(s, data)
            _apply_mqtt_brokers(s, data)
            _write_settings(s)
            mirror()
            return s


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
