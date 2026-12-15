# SPDX-License-Identifier: GPL-3.0-or-later
"""Wie viel neue Daten am Tag in den Puffer kommen, und welche Puffergröße sich daraus empfiehlt.

Jede Übertragung aus dem Puffer ins Repo (SSH-Sitzungen und HA-Backups) zählt
für ihren Tag. Die Empfehlung ist der stärkste Tag der letzten Wochen mit
Reserve: So passt alles eines Tages in den Puffer, auch wenn das Repo den
ganzen Tag belegt ist, und kein Client muss warten.
"""

import datetime as dt
import math
import os
import threading

from . import repo, util
from .i18n import tr

KEEP_DAYS = 30
RESERVE = 1.25
MIN_GIB = 2
_lock = threading.Lock()


def _file():
    return os.path.join(repo.workdir(), "inflow.json")


def record(nbytes, day=None):
    """Übertragene Bytes für einen Tag (Standard: heute) zählen; ältere Tage als KEEP_DAYS fallen weg."""
    if not nbytes:
        return
    day = day or util.now().date()
    oldest = (day - dt.timedelta(days=KEEP_DAYS)).isoformat()
    with _lock:
        days = {d: n for d, n in util.read_json(_file(), {}).items() if d > oldest}
        days[day.isoformat()] = days.get(day.isoformat(), 0) + int(nbytes)
        try:
            util.write_json(_file(), days)
        except OSError as e:
            util.log.warning(f"Tagesmenge für die Puffer-Empfehlung nicht gespeichert: {e}")


def recommendation():
    """Empfohlene Puffergröße in GiB mit Begründung, oder None ohne Daten."""
    if not util.is_mounted():
        return None
    try:
        days = util.read_json(_file(), {})
    except OSError:
        return None
    if not days:
        return None
    peak_day, peak = max(days.items(), key=lambda kv: kv[1])
    gib = max(MIN_GIB, math.ceil(peak * RESERVE / 2**30))
    return {"gib": gib, "peak_bytes": peak, "peak_day": peak_day, "days": len(days),
            "reason": tr("stärkster Tag ({short_date}) der letzten {days} Tage mit Daten: {gib} GiB, dazu 25 % Reserve", short_date=_short_date(peak_day), days=len(days), gib=_gib(peak))}


def _gib(nbytes):
    return f"{nbytes / 2**30:.1f}".replace(".", ",")


def _short_date(iso_day):
    return dt.date.fromisoformat(iso_day).strftime("%d.%m.")
