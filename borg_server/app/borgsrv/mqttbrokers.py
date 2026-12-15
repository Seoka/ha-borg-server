# SPDX-License-Identifier: GPL-3.0-or-later
"""MQTT-Broker in den Einstellungen: mehrere Broker, je Broker eine Auswahl der Daten.

Der Broker des eigenen Home Assistant (über den Supervisor) steht immer in der
Liste und lässt sich nur abschalten. Weitere Broker haben Adresse, Zugang und
TLS. Je Broker wählt man die Datengruppen (``DATA_GROUPS``) und bei den Clients
alle oder nur bestimmte. Passwörter verlassen die App nicht.
"""

import re
import secrets

from .i18n import tr, tr_later

SUPERVISOR = "homeassistant"
SOURCE_SUPERVISOR = "supervisor"
SOURCE_OWN = "own"
DATA_GROUPS = {
    "disk": tr_later("Platte & Speicher"),
    "smart": tr_later("SMART & Temperatur"),
    "maintenance": tr_later("Wartung"),
    "clients": tr_later("Clients"),
}
ALL_DATA = list(DATA_GROUPS)
ALL_CLIENTS = None
HOST_RE = re.compile(r"^[A-Za-z0-9.:\-\[\]]{1,253}$")
CLIENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ID_RE = re.compile(r"^[a-z0-9]{1,16}$")
MAX_NAME = 40
MAX_BROKERS = 10
MIGRATED_ID = "broker1"
OLD_KEYS = ("mqtt_host", "mqtt_port", "mqtt_user", "mqtt_password", "mqtt_tls")
SECRET = "password"


class BrokerError(ValueError):
    """Eingabe zu einem Broker ist ungültig; die Meldung ist für den Nutzer gedacht."""


def supervisor_broker(enabled=True):
    """Der Broker des eigenen Home Assistant mit allen Daten."""
    return {"id": SUPERVISOR, "source": SOURCE_SUPERVISOR, "name": tr("Home Assistant (dieser Host)"),
            "enabled": enabled, "data": list(ALL_DATA), "clients": ALL_CLIENTS}


def migrate(settings):
    """Einstellungen vor 0.5.9 (ein Broker in ``mqtt_*``) in die Broker-Liste übernehmen.

    Ein eigener Broker ersetzte bisher den des Supervisors: Dann wird er mit allen
    Daten übernommen und der Supervisor-Broker abgeschaltet, sonst bleibt alles beim
    Supervisor-Broker. Die alten Schlüssel verschwinden.
    """
    old = {k: settings.pop(k) for k in OLD_KEYS if k in settings}
    if "mqtt_brokers" in settings and settings["mqtt_brokers"] is not None:
        settings["mqtt_brokers"] = _with_supervisor(settings["mqtt_brokers"])
        return settings
    host = str(old.get("mqtt_host") or "").strip()
    brokers = [supervisor_broker(enabled=not host)]
    if host:
        brokers.append(_own_from_old(old, host))
    settings["mqtt_brokers"] = brokers
    return settings


def _own_from_old(old, host):
    user = str(old.get("mqtt_user") or "").strip()
    return {"id": MIGRATED_ID, "source": SOURCE_OWN, "name": host, "enabled": True, "host": host,
            "port": int(old.get("mqtt_port") or 1883), "user": user,
            SECRET: str(old.get("mqtt_password") or "") if user else "", "tls": bool(old.get("mqtt_tls")),
            "data": list(ALL_DATA), "clients": ALL_CLIENTS}


def _with_supervisor(brokers):
    if any(b.get("id") == SUPERVISOR for b in brokers):
        return brokers
    return [supervisor_broker(enabled=False)] + list(brokers)


def new_id():
    """Kurze, zufällige ID für einen neuen Broker."""
    return secrets.token_hex(4)


def public_view(brokers):
    """Broker für die Oberfläche: statt des Passworts nur, ob eins gespeichert ist."""
    return [{**{k: v for k, v in b.items() if k != SECRET}, "password_set": bool(b.get(SECRET))}
            for b in brokers]


def validate(entries, existing):
    """Broker-Liste aus der Oberfläche prüfen; leeres Passwort lässt das gespeicherte stehen."""
    if not isinstance(entries, list):
        raise BrokerError(tr("MQTT: Liste der Broker erwartet."))
    by_id = {b["id"]: b for b in existing}
    brokers = [_validated_entry(e, by_id) for e in entries]
    if sum(b["source"] == SOURCE_OWN for b in brokers) > MAX_BROKERS:
        raise BrokerError(tr("MQTT: höchstens {max_brokers} eigene Broker.", max_brokers=MAX_BROKERS))
    _ensure_unique(brokers)
    if not any(b["id"] == SUPERVISOR for b in brokers):
        brokers.insert(0, by_id.get(SUPERVISOR) or supervisor_broker(enabled=False))
    return brokers


def _validated_entry(entry, by_id):
    if not isinstance(entry, dict):
        raise BrokerError(tr("MQTT: ungültiger Eintrag."))
    broker_id = str(entry.get("id") or "")
    if broker_id == SUPERVISOR:
        return _validated_supervisor(entry)
    previous = by_id.get(broker_id) if ID_RE.match(broker_id) else None
    return _validated_own(entry, previous)


def _validated_supervisor(entry):
    return {**supervisor_broker(enabled=bool(entry.get("enabled"))), **_validated_selection(entry)}


def _validated_own(entry, previous):
    host = str(entry.get("host") or "").strip()
    if not host:
        raise BrokerError(tr("MQTT: Jeder eigene Broker braucht eine Adresse."))
    if not HOST_RE.match(host):
        raise BrokerError(tr("MQTT-Broker „{host}“: Hostname oder IP ohne Port.", host=host))
    user = str(entry.get("user") or "").strip()
    password = str(entry.get(SECRET) or "") or (previous or {}).get(SECRET, "")
    return {"id": previous["id"] if previous else new_id(), "source": SOURCE_OWN,
            "name": _validated_name(entry, host), "enabled": bool(entry.get("enabled", True)), "host": host,
            "port": _validated_port(entry.get("port"), host), "user": user, SECRET: password if user else "",
            "tls": bool(entry.get("tls")), **_validated_selection(entry)}


def _validated_name(entry, host):
    name = str(entry.get("name") or "").strip() or host
    if len(name) > MAX_NAME:
        raise BrokerError(tr("MQTT: Name höchstens {max_name} Zeichen.", max_name=MAX_NAME))
    return name


def _validated_port(value, host):
    try:
        port = int(value or 1883)
    except (TypeError, ValueError) as e:
        raise BrokerError(tr("MQTT-Broker „{host}“: Port ist eine Zahl.", host=host)) from e
    if not 1 <= port <= 65535:
        raise BrokerError(tr("MQTT-Broker „{host}“: Port 1 bis 65535.", host=host))
    return port


def _validated_selection(entry):
    data = entry.get("data", ALL_DATA)
    if not isinstance(data, list) or any(d not in DATA_GROUPS for d in data):
        raise BrokerError(tr("MQTT: unbekannte Datengruppe."))
    return {"data": [d for d in ALL_DATA if d in data], "clients": _validated_clients(entry.get("clients"))}


def _validated_clients(clients):
    if clients is ALL_CLIENTS:
        return ALL_CLIENTS
    if not isinstance(clients, list) or not all(isinstance(c, str) and CLIENT_NAME_RE.match(c) for c in clients):
        raise BrokerError(tr("MQTT: Clients als Liste von Namen."))
    return sorted(set(clients))


def _ensure_unique(brokers):
    seen = set()
    for b in brokers:
        key = b["id"] if b["source"] == SOURCE_SUPERVISOR else (b["host"].lower(), b["port"])
        if key in seen:
            raise BrokerError(tr("MQTT: „{name}“ steht doppelt in der Liste.", name=b['name']))
        seen.add(key)


def connection(broker):
    """Zugang eines eigenen Brokers im Format von ``supervisor.mqtt()``."""
    return {"host": broker["host"], "port": broker["port"], "username": broker["user"],
            "password": broker[SECRET], "ssl": broker["tls"]}


def selection(broker):
    """Was an diesen Broker geht: Datengruppen und Clients (None = alle)."""
    return {"data": list(broker["data"]), "clients": broker["clients"]}
