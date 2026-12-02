# SPDX-License-Identifier: GPL-3.0-or-later
import datetime as dt

import pytest
from borgsrv import naming

T = dt.datetime(2026, 3, 4, 5, 6, 7, 890123).astimezone()


def test_default_roundtrip():
    name = naming.format_name(naming.DEFAULT_TEMPLATE, "seoka-dev", T)
    assert name == "seoka-dev-2026-03-04-05-06-07"
    assert naming.parse(naming.DEFAULT_TEMPLATE, name) == ("seoka-dev", None, False)
    assert naming.parse(naming.DEFAULT_TEMPLATE, name + ".checkpoint") == ("seoka-dev", None, True)
    assert naming.parse(naming.DEFAULT_TEMPLATE, name + "+2.checkpoint.3") == ("seoka-dev", None, True)
    assert naming.parse(naming.DEFAULT_TEMPLATE, "fremd") is None


@pytest.mark.parametrize("fmt", list(naming.DATE_TOKENS))
def test_every_date_token_is_readable(fmt):
    tpl = "{clientname}_{now:" + fmt + "}"
    assert naming.validate(tpl) == tpl
    name = naming.format_name(tpl, "c", T)
    assert naming.owner(tpl, name) == "c"


def test_all_variables():
    tpl = "{clientname}.{utcnow:YYYY[KW]WW}.{end:HH-mm}.{counter:4}"
    assert naming.validate(tpl) == tpl
    end = T + dt.timedelta(hours=1)
    name = naming.format_name(tpl, "a", T, end, 7)
    assert name.endswith(".0007")
    assert naming.parse(tpl, name) == ("a", 7, False)
    assert naming.uses_counter(tpl)
    assert not naming.uses_counter(naming.DEFAULT_TEMPLATE)
    assert naming.next_counter(tpl, "a", [name, naming.format_name(tpl, "b", T, end, 99), "x"]) == 8
    assert naming.next_counter(tpl, "neu", []) == 1


def test_old_default_is_upgraded():
    assert naming.validate(naming.OLD_DEFAULT) == naming.DEFAULT_TEMPLATE


@pytest.mark.parametrize("tpl, msg", [
    ("", "fehlt"),
    ("x" * 121, "zu lang"),
    ("{now}", "genau einmal"),
    ("{clientname}{clientname}{now}", "genau einmal"),
    ("{clientname}-x", "Zeitpunkt"),
    ("{clientname}-{now}-{counter}-{counter}", "nur einmal"),
    ("{clientname}{now}", "Trennzeichen"),
    ("{clientname}-{now", "schließende }"),
    ("{clientname}-}{now}", "ohne {"),
    ("{clientname}-{foo}", "Unbekannte Variable"),
    ("{clientname}-{now:YYYY[}", "schließende ]"),
    ("{clientname}-{now:YYYY MM}", "nicht erlaubt"),
    ("{clientname}-{counter:0}-{now}", "Stellenzahl"),
    ("{clientname:x}-{now}", "kein Format"),
    ("{clientname} {now}", "nicht erlaubt"),
    ("{clientname}-{now}.checkpoint", "eindeutig"),
])
def test_invalid_templates(tpl, msg):
    with pytest.raises(naming.TemplateError, match=msg):
        naming.validate(tpl)


def test_unique_name_adds_suffix():
    base = naming.format_name(naming.DEFAULT_TEMPLATE, "c", T)
    assert naming.unique_name(naming.DEFAULT_TEMPLATE, "c", T, set()) == base
    assert naming.unique_name(naming.DEFAULT_TEMPLATE, "c", T, {base}) == base + "+2"
    assert naming.unique_name(naming.DEFAULT_TEMPLATE, "c", T, {base, base + "+2"}, suffix="") == base + "+3"
    assert naming.unique_name(naming.DEFAULT_TEMPLATE, "c", T, {base}, suffix=".checkpoint") == base + ".checkpoint"


def test_unique_name_gives_up(monkeypatch):
    class Everything:
        def __contains__(self, x):
            return True
    with pytest.raises(RuntimeError):
        naming.unique_name(naming.DEFAULT_TEMPLATE, "c", T, Everything())


def test_owner_prefers_longest_known_client():
    tpl = "{clientname}-{now:YYYY}"
    # "a-b-2026" lässt sich als a oder a-b lesen: mit bekannten Clients gewinnt der längste
    assert naming.owner(tpl, "a-b-2026", ["a", "a-b"]) == "a-b"
    assert naming.owner(tpl, "zzz-2026", ["a"]) == "zzz"
    assert naming.owner(tpl, "???", ["a"]) is None


def test_help_and_preview():
    h = naming.help_table(T)
    assert {v["name"] for v in h["variables"]} >= {"{clientname}", "{counter}"}
    assert any(t["token"] == "YYYY" and t["value"] == "2026" for t in h["tokens"])
    assert naming.help_table()["notes"]
    assert naming.preview("{clientname}-{counter:3}-{now:YY}", now=T) == "seoka-dev-042-26"
    assert naming.preview(naming.DEFAULT_TEMPLATE)
    with pytest.raises(naming.TemplateError):
        naming.preview("{now}")
