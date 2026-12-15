# SPDX-License-Identifier: GPL-3.0-or-later
"""App-Optionen aus Versionen vor 0.4.4 übernehmen und aus der Konfiguration entfernen.

Bis 0.4.3 standen Clients und das Formatieren in den App-Optionen. Der
Supervisor behält solche Einträge nach einem Update und meldet sie dann
regelmäßig als unbekannt. Beim Start übernimmt die App, was heute noch
eine Bedeutung hat, und entfernt danach die alten Einträge:

- ``clients``: als SSH-Clients in den Client-Store, sofern Name und Schlüssel
  noch frei sind. Bleibt in den Optionen, solange ein Client nicht
  übernommen werden konnte, damit nichts verloren geht.
- ``filesystem``, ``label``, ``mount_options``, ``format_erase``,
  ``format_confirm``: gehörten nur zum Formatieren über die Konfiguration.
  Dateisystem und Label trägt die formatierte Platte selbst, der Dialog in
  der Oberfläche fragt beides bei jedem Formatieren ab. Nichts zu übernehmen.
"""

from dataclasses import dataclass, field

from . import store, supervisor
from .sources import ssh

CLIENTS = "clients"
FORMAT_OPTIONS = ("filesystem", "label", "mount_options", "format_erase", "format_confirm")
LEGACY_OPTIONS = (CLIENTS,) + FORMAT_OPTIONS
OLD_KEEP_PREFIX = "keep_"


@dataclass
class Result:
    """Was beim Aufräumen passiert ist (für das Log)."""

    imported: list = field(default_factory=list)
    already_present: list = field(default_factory=list)
    failed: dict = field(default_factory=dict)
    removed: list = field(default_factory=list)
    kept: list = field(default_factory=list)
    write_failed: bool = False


def client_from_old_option(old):
    """Client im Format bis 0.4.3 (Eintrag der Option ``clients``) als Eingabe für den heutigen Client-Store."""
    keep = {rule: old[OLD_KEEP_PREFIX + rule] for rule in store.KEEP_KEYS if old.get(OLD_KEEP_PREFIX + rule)}
    keep_within = old.get("keep_within") or ""
    has_rules = bool(keep or keep_within)
    return {
        "name": old.get("name", ""),
        "public_key": old.get("public_key", ""),
        "allowed_from": old.get("allowed_from") or "",
        "retention": "custom" if old.get("prune") and has_rules else "alle",
        "keep": keep,
        "keep_within": keep_within,
    }


def import_clients(client_store, old_clients, result):
    """Alte Clients in den Store übernehmen; schon vorhandene (gleicher Name oder Schlüssel) bleiben unverändert."""
    for old in old_clients:
        name = str(old.get("name", ""))
        if ssh.has_name_or_key(client_store, name, old.get("public_key")):
            result.already_present.append(name)
            continue
        try:
            client_store.upsert(client_from_old_option(old))
            result.imported.append(name)
        except store.ValidationError as e:
            result.failed[name or "?"] = str(e)


def migrate(client_store):
    """Alte Optionen übernehmen und entfernen; liefert ein ``Result`` (leer, wenn es nichts zu tun gab)."""
    result = Result()
    options = supervisor.stored_options()
    legacy = [k for k in LEGACY_OPTIONS if k in options]
    if not legacy:
        return result
    if CLIENTS in options:
        import_clients(client_store, options.get(CLIENTS) or [], result)
    result.kept = [CLIENTS] if result.failed else []
    result.removed = [k for k in legacy if k not in result.kept]
    if result.removed:
        remaining = {k: v for k, v in options.items() if k not in result.removed}
        result.write_failed = not supervisor.replace_options(remaining)
    return result
