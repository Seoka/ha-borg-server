# SPDX-License-Identifier: GPL-3.0-or-later
"""Eigene Gruppen der Übersicht: Name, Regeln, Sortierung, anfangs eingeklappt und Reihenfolge.

Gespeichert in settings.json unter ``overview_layout``. Die Regeln wertet die Oberfläche aus (sie kennt
den Zustand jedes Clients); hier wird nur geprüft und bereinigt. ``groups`` ist None, solange niemand
eigene Gruppen angelegt hat: Dann gruppiert die Oberfläche nach Art (Gruppen ``art-<art>``).

Ein Client steht in jeder Gruppe, deren Regeln passen, und zusätzlich in jeder Gruppe, der er von Hand
zugeordnet ist (``assign``: Client → Liste von Gruppen). Passt keine, steht er unter „Ohne Gruppe“ (``REST``).
"""

import re

from . import core, sources
from .i18n import tr

REST = "rest"
KIND_GROUP_PREFIX = "art-"
GROUP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
NAME_MAX = 40
VALUE_MAX = 64
MAX_GROUPS = 50
MAX_RULES = 20
MAX_DEPTH = 3
MAX_ENTRIES = 500
JOINS = ("and", "or")
JOIN_OF_OLD_MATCH = {"any": "or", "all": "and"}
SORTS = ("manual", "name", "last_backup", "state")
STATES = ("ok", "problem", "active")
TEXT_OPS = ("is", "not", "contains", "not_contains", "starts", "ends", "regex")
FIELDS = {"kind": ("is", "not"), "name": TEXT_OPS, "state": ("is", "not")}


def layout(stored, clients):
    """Gespeicherte Einstellungen, bereinigt um gelöschte Clients und Gruppen."""
    stored = stored if isinstance(stored, dict) else {}
    names = {c["name"] for c in clients}
    groups = stored.get("groups") if isinstance(stored.get("groups"), list) else None
    if groups is not None:
        groups = [_with_condition(g) for g in groups if isinstance(g, dict)]
    if groups is None:
        group_ids = {KIND_GROUP_PREFIX + kind for kind in sources.KINDS} | {REST}
    else:
        group_ids = {g["id"] for g in groups} | {REST}
    assign = stored.get("assign") if isinstance(stored.get("assign"), dict) else {}
    chosen = {n: _known_unique(_as_list(g), group_ids - {REST}) for n, g in assign.items() if n in names}
    return {"groups": groups,
            "assign": {n: ids for n, ids in chosen.items() if ids},
            "order": _known_unique(stored.get("order"), names)}


def validated(data, current):
    """Änderung ``data`` geprüft auf ``current`` angewandt; ValidationError bei ungültigen Angaben."""
    if not isinstance(data, dict):
        _reject()
    result = dict(current)
    if "groups" in data:
        result["groups"] = None if data["groups"] is None else _groups(data["groups"])
    if "assign" in data:
        result["assign"] = _assign(data["assign"])
    if "order" in data:
        result["order"] = _strings(data["order"])
    return result


def _with_condition(group):
    if "when" in group:
        return group
    old = {k: v for k, v in group.items() if k not in ("match", "rules")}
    return {**old, "when": {"join": JOIN_OF_OLD_MATCH.get(group.get("match"), "or"), "items": group.get("rules") or []}}


def _as_list(value):
    return [value] if isinstance(value, str) else value


def _known_unique(values, known):
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(v for v in values if isinstance(v, str) and v in known))


def _reject(detail=None):
    message = tr("Gruppen der Übersicht: ungültige Angabe.")
    raise core.ValidationError(f"{message} {detail}" if detail else message)


def _strings(values):
    if not isinstance(values, list) or len(values) > MAX_ENTRIES or not all(isinstance(v, str) for v in values):
        _reject()
    return values


def _assign(values):
    if not isinstance(values, dict) or len(values) > MAX_ENTRIES:
        _reject()
    lists = {k: _as_list(v) for k, v in values.items()}
    if not all(isinstance(k, str) and isinstance(v, list) and len(v) <= MAX_GROUPS for k, v in lists.items()):
        _reject()
    return {k: _strings(v) for k, v in lists.items()}


def _groups(values):
    if not isinstance(values, list) or len(values) > MAX_GROUPS:
        _reject()
    groups = [_group(g) for g in values]
    if len({g["id"] for g in groups}) != len(groups):
        _reject()
    return groups


def _group(value):
    if not isinstance(value, dict):
        _reject()
    group_id = value.get("id")
    if not isinstance(group_id, str) or not GROUP_ID_RE.match(group_id) or group_id == REST:
        _reject()
    name = str(value.get("name") or "").strip()
    if not name or len(name) > NAME_MAX:
        _reject(tr("Gruppenname: 1 bis {name_max} Zeichen.", name_max=NAME_MAX))
    sort = value.get("sort") or "manual"
    if sort not in SORTS:
        _reject()
    when = _condition(_with_condition(value)["when"], 1)
    if _rule_count(when) > MAX_RULES:
        _reject(tr("Höchstens {max_rules} Regeln je Gruppe.", max_rules=MAX_RULES))
    return {"id": group_id, "name": name, "sort": sort, "folded": value.get("folded") is True, "when": when}


def _condition(value, depth):
    if not isinstance(value, dict) or value.get("join") not in JOINS or not isinstance(value.get("items"), list):
        _reject()
    if depth > MAX_DEPTH:
        _reject(tr("Klammern höchstens {max_depth} Ebenen tief.", max_depth=MAX_DEPTH))
    if len(value["items"]) > MAX_RULES:
        _reject(tr("Höchstens {max_rules} Regeln je Gruppe.", max_rules=MAX_RULES))
    items = [_condition(i, depth + 1) if isinstance(i, dict) and "join" in i else _rule(i) for i in value["items"]]
    return {"join": value["join"], "items": items}


def _rule_count(condition):
    return sum(_rule_count(i) if "join" in i else 1 for i in condition["items"])


def _rule(value):
    if not isinstance(value, dict):
        _reject()
    field, op = value.get("field"), value.get("op")
    if field not in FIELDS or op not in FIELDS[field]:
        _reject()
    text = str(value.get("value") or "").strip()
    if not text or len(text) > VALUE_MAX:
        _reject(tr("Regel: Wert fehlt oder ist zu lang."))
    if (field == "kind" and text not in sources.KINDS) or (field == "state" and text not in STATES):
        _reject()
    if op == "regex":
        try:
            re.compile(text)
        except re.error:
            _reject(tr("Regel: Muster (Regex) ist ungültig."))
    return {"field": field, "op": op, "value": text}
