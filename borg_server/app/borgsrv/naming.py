"""Festes Namensschema der Archive im gemeinsamen Repo.

Schema-Bausteine: ``{clientname}`` sowie YYYY, MM, DD, HH, mm, ss (Ortszeit).
Alles andere wird wörtlich übernommen (erlaubt: A–Z, a–z, 0–9, ``.``, ``-``, ``_``).
Wird auch vom Serve-Wächter benutzt, darum ohne Abhängigkeiten zur App.
"""

import datetime as dt
import re

DEFAULT_TEMPLATE = "{clientname}-YYYY-MM-DD-HH-mm-ss"
CLIENT_TOKEN = "{clientname}"
DATE_TOKENS = {"YYYY": ("Y", 4), "MM": ("M", 2), "DD": ("D", 2), "HH": ("h", 2), "mm": ("m", 2), "ss": ("s", 2)}
CHECKPOINT_RE = r"\.checkpoint(\.\d+)?"
LITERAL_RE = re.compile(r"^[A-Za-z0-9._-]$")
CLIENT_NAME_RE = r"[a-z0-9][a-z0-9_-]{0,31}"


class TemplateError(ValueError):
    pass


def tokens(template):
    """Schema in Bausteine zerlegen: ("client",), ("date", Kürzel) oder ("lit", Zeichen)."""
    out, i = [], 0
    while i < len(template):
        if template.startswith(CLIENT_TOKEN, i):
            out.append(("client", None))
            i += len(CLIENT_TOKEN)
            continue
        for tok in DATE_TOKENS:
            if template.startswith(tok, i):
                out.append(("date", tok))
                i += len(tok)
                break
        else:
            c = template[i]
            if not LITERAL_RE.match(c):
                raise TemplateError(f"Zeichen „{c}“ ist im Namensschema nicht erlaubt.")
            out.append(("lit", c))
            i += 1
    return out


def validate(template):
    template = (template or "").strip()
    if not template or len(template) > 100:
        raise TemplateError("Namensschema fehlt oder ist zu lang.")
    toks = tokens(template)
    if sum(1 for t in toks if t[0] == "client") != 1:
        raise TemplateError("Das Namensschema braucht genau einmal {clientname}.")
    for tok in DATE_TOKENS:
        n = sum(1 for t in toks if t == ("date", tok))
        if n != 1:
            raise TemplateError(f"Das Namensschema braucht genau einmal {tok} (YYYY MM DD HH mm ss).")
    sample = format_name(template, "client-x", dt.datetime(2026, 1, 2, 3, 4, 5))
    if parse(template, sample) != ("client-x", dt.datetime(2026, 1, 2, 3, 4, 5), False):
        raise TemplateError("Das Namensschema ist nicht eindeutig lesbar (Trennzeichen zwischen den Bausteinen?).")
    return template


def _local(t):
    """Aware datetime -> naive Ortszeit; naive bleibt naive (gilt als Ortszeit)."""
    if t.tzinfo is not None:
        t = t.astimezone().replace(tzinfo=None)
    return t


def format_name(template, client, t):
    t = _local(t)
    vals = {"YYYY": f"{t.year:04d}", "MM": f"{t.month:02d}", "DD": f"{t.day:02d}",
            "HH": f"{t.hour:02d}", "mm": f"{t.minute:02d}", "ss": f"{t.second:02d}"}
    out = []
    for kind, val in tokens(template):
        out.append(client if kind == "client" else vals[val] if kind == "date" else val)
    return "".join(out)


def _regex(template, client=None):
    parts = []
    for kind, val in tokens(template):
        if kind == "client":
            parts.append(f"(?P<client>{re.escape(client) if client else CLIENT_NAME_RE})")
        elif kind == "date":
            group, width = DATE_TOKENS[val]
            parts.append(f"(?P<{group}>\\d{{{width}}})")
        else:
            parts.append(re.escape(val))
    return "".join(parts)


def parse(template, name):
    """Name -> (client, Ortszeit naiv, ist_checkpoint) oder None."""
    m = re.fullmatch(_regex(template) + f"(?P<cp>{CHECKPOINT_RE})?", name)
    if not m:
        return None
    try:
        t = dt.datetime(int(m["Y"]), int(m["M"]), int(m["D"]), int(m["h"]), int(m["m"]), int(m["s"]))
    except ValueError:
        return None
    return m["client"], t, bool(m["cp"])


def owner(template, name):
    p = parse(template, name)
    return p[0] if p else None


def glob(template, client):
    """borg-Glob, der genau die Archive dieses Clients trifft (prune hängt Checkpoints selbst an)."""
    out = []
    for kind, val in tokens(template):
        if kind == "client":
            out.append("".join(f"[{c}]" if c in "*?[]" else c for c in client))
        elif kind == "date":
            out.append("[0-9]" * DATE_TOKENS[val][1])
        else:
            out.append(f"[{val}]" if val in "*?[]" else val)
    return "".join(out)


def unique_name(template, client, t, existing, suffix=""):
    """Name für Zeitpunkt t; ist er belegt, eine Sekunde weiter."""
    t = _local(t)
    for _ in range(3600):
        name = format_name(template, client, t) + suffix
        if name not in existing:
            return name
        t += dt.timedelta(seconds=1)
    raise RuntimeError("Kein freier Archivname gefunden.")
