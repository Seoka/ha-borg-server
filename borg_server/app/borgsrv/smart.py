# SPDX-License-Identifier: GPL-3.0-or-later
"""SMART-Zustand der Backup-Platte. Weckt eine schlafende Platte nicht auf."""

import json

from . import util

_last = {"state": "unbekannt"}


def read(dev):
    global _last
    if not dev:
        return _last
    for extra in ([], ["-d", "sat"]):
        r = util.run(["smartctl", "-j", "-H", "-A", "-n", "standby", *extra, dev], timeout=60)
        try:
            data = json.loads(r.stdout or "{}")
        except json.JSONDecodeError:
            continue
        msgs = " ".join(m.get("string", "") for m in data.get("smartctl", {}).get("messages", []))
        if "STANDBY" in msgs.upper():
            return {**_last, "sleeping": True}
        if "smart_status" not in data:
            continue
        attrs = {a.get("id"): a for a in data.get("ata_smart_attributes", {}).get("table", [])}

        def raw(i, attrs=attrs):
            a = attrs.get(i)
            return a.get("raw", {}).get("value") if a else None

        passed = data["smart_status"].get("passed")
        realloc, pending = raw(5), raw(197)
        warn = bool(realloc) or bool(pending)
        _last = {
            "state": "OK" if passed and not warn else ("Warnung" if passed else "FEHLER"),
            "passed": passed,
            "temperature": (data.get("temperature") or {}).get("current"),
            "power_on_hours": (data.get("power_on_time") or {}).get("hours"),
            "reallocated": realloc,
            "pending": pending,
            "model": data.get("model_name"),
            "sleeping": False,
            "read_at": util.iso(util.now()),
        }
        return _last
    if _last.get("state") == "unbekannt":
        _last = {"state": "nicht verfügbar"}
    return _last
