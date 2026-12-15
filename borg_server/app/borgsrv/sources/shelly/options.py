# SPDX-License-Identifier: GPL-3.0-or-later
"""Einstellungen eines Shelly-Clients: Adresse, Zeitfenster der Vollsicherung und Neustart-Bedingungen."""

import re

from ... import core
from ...i18n import tr

PREFIX = "shelly-"
DEFAULT_PORT = 80
MAX_WATTS = 100000
ADDRESS_RE = re.compile(r"^(?P<host>[A-Za-z0-9.\-]{1,253})(:(?P<port>[0-9]{1,5}))?$")
TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
DEFAULTS = {
    "full_backup_from": "03:30",
    "full_backup_to": "06:30",
    "reboot_allowed": True,
    "reboot_only_when_off": True,
    "reboot_max_watts": 5,
}


def host_port(client):
    """IP und Port eines Shellys; alte Clients hatten den Port noch in der Adresse."""
    match = ADDRESS_RE.match(str(client.get("address") or ""))
    host = match["host"] if match else client.get("address")
    return host, int(client.get("port") or (match and match["port"]) or DEFAULT_PORT)


def endpoint(client):
    """Wo die App den Shelly fragt: „IP“ oder, bei anderem Port als 80, „IP:Port“."""
    host, port = host_port(client)
    return host if port == DEFAULT_PORT else f"{host}:{port}"


def window(client):
    """Zeitfenster (von, bis) der Vollsicherung einer Shelly."""
    values = options(client)
    return values["full_backup_from"], values["full_backup_to"]


def options(client):
    """Uhrzeit und Neustart-Bedingungen einer Shelly, fehlende Felder mit Standardwerten.

    Entweder ``reboot_only_when_off`` (dann zählt die Watt-Grenze nicht) oder höchstens ``reboot_max_watts``
    (None heißt: Strom egal).
    """
    values = dict(DEFAULTS)
    values.update({k: client[k] for k in DEFAULTS if k in client})
    return values


def validated_time(value):
    """Uhrzeit als HH:MM oder Fehler."""
    at = str(value or "").strip()
    if not TIME_RE.match(at):
        raise core.ValidationError(tr("Zeitfenster: Uhrzeiten als HH:MM, z. B. 03:30."))
    return at


def validated_watts(value):
    """Watt-Grenze als Zahl, leer heißt None (Strom egal)."""
    if value is None or str(value).strip() == "":
        return None
    try:
        watts = float(str(value).replace(",", "."))
    except ValueError as e:
        raise core.ValidationError(tr("Höchstens Watt: eine Zahl, z. B. 5, oder leer für egal.")) from e
    if not 0 <= watts <= MAX_WATTS:
        raise core.ValidationError(tr("Höchstens Watt: 0 bis {max_watts}.", max_watts=MAX_WATTS))
    return int(watts) if watts.is_integer() else watts


def validated_address(value, port):
    """(IP, Port) aus Adresse und optionalem Port-Feld oder Fehler."""
    match = ADDRESS_RE.match(str(value or "").strip())
    if not match:
        raise core.ValidationError(tr("Adresse des Shellys: IP (z. B. 192.168.178.70), ohne http:// und ohne Port."))
    port_text = str(port if port not in (None, "") else match["port"] or DEFAULT_PORT).strip()
    if not port_text.isdigit() or not 0 < int(port_text) < 65536:
        raise core.ValidationError(tr("Port des Shellys: 1 bis 65535, normalerweise 80."))
    return match["host"], int(port_text)


def full_backup_rule(values):
    """Die Neustart-Bedingungen einer Shelly in einem Satz."""
    if not values["reboot_allowed"]:
        return tr("kein volles Backup (Neustart ausgeschaltet).")
    conditions = [tr("sich etwas geändert hat")]
    if values["reboot_only_when_off"]:
        conditions.append(tr("nichts eingeschaltet ist"))
    elif values["reboot_max_watts"] is not None:
        conditions.append(tr("höchstens {reboot_max_watts} W fließen", reboot_max_watts=values['reboot_max_watts']))
    joined = conditions[0] if len(conditions) == 1 else ", ".join(conditions[:-1]) + " und " + conditions[-1]
    return tr("volles Backup mit Neustart, nur wenn {joined}.", joined=joined)
