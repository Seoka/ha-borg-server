# SPDX-License-Identifier: GPL-3.0-or-later
import datetime as dt

from borgsrv import inflow, util

GiB = 2**30


def test_recommendation_from_strongest_day(mounted):
    assert inflow.recommendation() is None
    today = dt.date(2026, 12, 4)
    inflow.record(0, today)
    inflow.record(3 * GiB, today)
    inflow.record(1 * GiB, today)
    inflow.record(1 * GiB, today - dt.timedelta(days=1))
    r = inflow.recommendation()
    assert r["gib"] == 5 and r["peak_bytes"] == 4 * GiB and r["peak_day"] == "2026-12-04" and r["days"] == 2
    assert "(04.12.)" in r["reason"] and "4,0 GiB" in r["reason"] and "25 %" in r["reason"]


def test_small_days_give_minimum_and_old_days_fall_away(mounted):
    first = dt.date(2026, 10, 1)
    inflow.record(50 * GiB, first)
    inflow.record(10, first + dt.timedelta(days=inflow.KEEP_DAYS + 1))
    r = inflow.recommendation()
    assert r["gib"] == inflow.MIN_GIB and r["days"] == 1


def test_unmounted_or_unwritable(monkeypatch, mounted, caplog):
    monkeypatch.setattr(util, "write_json", lambda *a, **k: (_ for _ in ()).throw(OSError("ro")))
    inflow.record(GiB)
    assert "nicht gespeichert" in caplog.text and inflow.recommendation() is None
    monkeypatch.setattr(util, "is_mounted", lambda: False)
    assert inflow.recommendation() is None
