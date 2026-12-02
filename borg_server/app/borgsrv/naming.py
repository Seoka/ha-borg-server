# SPDX-License-Identifier: GPL-3.0-or-later
"""Festes Namensschema der Archive im gemeinsamen Repo.

Schema = Text mit Variablen in geschweiften Klammern, z. B.
``{clientname}-{now:YYYY-MM-DD-HH-mm-ss}``. Variablen und Datumsformate siehe
VARIABLES und DATE_TOKENS. Nur der Server setzt die Werte ein (nichts kommt
vom Client außer dem Zeitpunkt des Backups), darum lässt sich aus dem Namen
sicher ablesen, welchem Client ein Archiv gehört.
Wird auch vom Serve-Wächter benutzt, darum ohne Abhängigkeiten zur App.
"""

import datetime as dt
import re

DEFAULT_TEMPLATE = "{clientname}-{now:YYYY-MM-DD-HH-mm-ss}"
OLD_DEFAULT = "{clientname}-YYYY-MM-DD-HH-mm-ss"     # Schreibweise von 0.4.7
DEFAULT_DATE_FORMAT = "YYYY-MM-DD-HH-mm-ss"
CHECKPOINT_RE = r"\.checkpoint(\.\d+)?"
CLIENT_NAME_RE = r"[a-z0-9][a-z0-9_-]{0,31}"
LITERAL_RE = re.compile(r"[A-Za-z0-9._-]")
DUP_SEP = "+"         # kommt sonst nirgends vor: eindeutig lesbar

MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember"]
MONTHS_SHORT = ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"]
DAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
DAYS_SHORT = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def _alt(words):
    return "(?:" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + ")"


# Kürzel -> (Beschreibung, Wert(t), Regex). Längere Kürzel zuerst prüfen.
DATE_TOKENS = {
    "YYYY": ("Jahr, vierstellig", lambda t: f"{t.year:04d}", r"\d{4}"),
    "YY": ("Jahr, zweistellig", lambda t: f"{t.year % 100:02d}", r"\d{2}"),
    "Q": ("Quartal 1–4", lambda t: str((t.month - 1) // 3 + 1), r"[1-4]"),
    "MMMM": ("Monatsname", lambda t: MONTHS[t.month - 1], _alt(MONTHS)),
    "MMM": ("Monatsname kurz", lambda t: MONTHS_SHORT[t.month - 1], _alt(MONTHS_SHORT)),
    "MM": ("Monat 01–12", lambda t: f"{t.month:02d}", r"\d{2}"),
    "M": ("Monat 1–12", lambda t: str(t.month), r"\d{1,2}"),
    "GGGG": ("Jahr der Kalenderwoche (ISO)", lambda t: f"{t.isocalendar()[0]:04d}", r"\d{4}"),
    "WW": ("Kalenderwoche 01–53 (ISO)", lambda t: f"{t.isocalendar()[1]:02d}", r"\d{2}"),
    "W": ("Kalenderwoche 1–53 (ISO)", lambda t: str(t.isocalendar()[1]), r"\d{1,2}"),
    "DDDD": ("Tag im Jahr 001–366", lambda t: f"{t.timetuple().tm_yday:03d}", r"\d{3}"),
    "DDD": ("Tag im Jahr 1–366", lambda t: str(t.timetuple().tm_yday), r"\d{1,3}"),
    "DD": ("Tag 01–31", lambda t: f"{t.day:02d}", r"\d{2}"),
    "D": ("Tag 1–31", lambda t: str(t.day), r"\d{1,2}"),
    "dddd": ("Wochentag", lambda t: DAYS[t.weekday()], _alt(DAYS)),
    "ddd": ("Wochentag kurz", lambda t: DAYS_SHORT[t.weekday()], _alt(DAYS_SHORT)),
    "E": ("Wochentag 1–7 (Mo = 1)", lambda t: str(t.isoweekday()), r"[1-7]"),
    "HH": ("Stunde 00–23", lambda t: f"{t.hour:02d}", r"\d{2}"),
    "H": ("Stunde 0–23", lambda t: str(t.hour), r"\d{1,2}"),
    "mm": ("Minute 00–59", lambda t: f"{t.minute:02d}", r"\d{2}"),
    "m": ("Minute 0–59", lambda t: str(t.minute), r"\d{1,2}"),
    "ss": ("Sekunde 00–59", lambda t: f"{t.second:02d}", r"\d{2}"),
    "s": ("Sekunde 0–59", lambda t: str(t.second), r"\d{1,2}"),
    "SSSSSS": ("Mikrosekunden", lambda t: f"{t.microsecond:06d}", r"\d{6}"),
    "SSS": ("Millisekunden", lambda t: f"{t.microsecond // 1000:03d}", r"\d{3}"),
    "SS": ("Hundertstel", lambda t: f"{t.microsecond // 10000:02d}", r"\d{2}"),
    "S": ("Zehntel", lambda t: str(t.microsecond // 100000), r"\d"),
    "X": ("Unix-Zeit in Sekunden", lambda t: str(int(t.timestamp())), r"\d+"),
}
_DATE_ORDER = sorted(DATE_TOKENS, key=len, reverse=True)

# Variable -> (Beschreibung, Beispiel-Schreibweise)
VARIABLES = {
    "clientname": ("Name des Clients (Pflicht, genau einmal)", "{clientname}"),
    "now": ("Startzeit des Backups, Ortszeit. Format nach dem Doppelpunkt, ohne Format "
            + DEFAULT_DATE_FORMAT, "{now:YYYY-MM-DD-HH-mm-ss}"),
    "utcnow": ("Startzeit des Backups in UTC", "{utcnow:YYYY-MM-DD-HH-mm-ss}"),
    "end": ("Endzeit des Backups, Ortszeit", "{end:HH-mm}"),
    "counter": ("Laufende Nummer der Backups dieses Clients; {counter:4} = vierstellig mit Nullen",
                "{counter:4}"),
}
TIME_VARS = ("now", "utcnow", "end")


class TemplateError(ValueError):
    pass


# Zerlegen ------------------------------------------------------------------------

def _date_parts(fmt):
    """Datumsformat -> [("tok", Kürzel) | ("lit", Text)]; [Text] wird wörtlich übernommen."""
    out, i = [], 0
    while i < len(fmt):
        if fmt[i] == "[":
            j = fmt.find("]", i)
            if j < 0:
                raise TemplateError("Im Datumsformat fehlt eine schließende ].")
            for c in fmt[i + 1:j]:
                out.append(("lit", c))
            i = j + 1
            continue
        for tok in _DATE_ORDER:
            if fmt.startswith(tok, i):
                out.append(("tok", tok))
                i += len(tok)
                break
        else:
            out.append(("lit", fmt[i]))
            i += 1
    return out


def parts(template):
    """Schema -> [("lit", Zeichen) | ("var", Name, Argument)]."""
    out, i = [], 0
    while i < len(template):
        c = template[i]
        if c == "{":
            j = template.find("}", i)
            if j < 0:
                raise TemplateError("Im Namensschema fehlt eine schließende }.")
            name, _, arg = template[i + 1:j].partition(":")
            if name not in VARIABLES:
                raise TemplateError(f"Unbekannte Variable {{{name}}}. Erlaubt: "
                                    + ", ".join("{" + v + "}" for v in VARIABLES))
            if name in TIME_VARS:
                for kind, val in _date_parts(arg or DEFAULT_DATE_FORMAT):
                    if kind == "lit" and not LITERAL_RE.match(val):
                        raise TemplateError(f"Zeichen „{val}“ ist im Datumsformat nicht erlaubt.")
            elif name == "counter":
                if arg and not re.fullmatch(r"[1-9]", arg):
                    raise TemplateError("{counter:N}: N ist die Stellenzahl 1–9.")
            elif arg:
                raise TemplateError(f"{{{name}}} hat kein Format.")
            out.append(("var", name, arg))
            i = j + 1
            continue
        if c == "}":
            raise TemplateError("Im Namensschema steht eine } ohne {.")
        if not LITERAL_RE.match(c):
            raise TemplateError(f"Zeichen „{c}“ ist im Namensschema nicht erlaubt (nur A–Z, a–z, 0–9, . - _).")
        out.append(("lit", c))
        i += 1
    return out


def validate(template):
    template = (template or "").strip()
    if template == OLD_DEFAULT:
        template = DEFAULT_TEMPLATE
    if not template or len(template) > 120:
        raise TemplateError("Namensschema fehlt oder ist zu lang.")
    ps = parts(template)
    names = [p[1] for p in ps if p[0] == "var"]
    if names.count("clientname") != 1:
        raise TemplateError("Das Namensschema braucht genau einmal {clientname}.")
    if not any(n in TIME_VARS for n in names):
        raise TemplateError("Das Namensschema braucht einen Zeitpunkt: {now:…}, {utcnow:…} oder {end:…}.")
    if names.count("counter") > 1:
        raise TemplateError("{counter} darf nur einmal vorkommen.")
    k = next(i for i, p in enumerate(ps) if p[:2] == ("var", "clientname"))
    for n in (k - 1, k + 1):
        if 0 <= n < len(ps) and ps[n][0] == "var":
            raise TemplateError("Zwischen {clientname} und der nächsten Variable muss ein Trennzeichen stehen.")
    t = dt.datetime(2026, 3, 4, 5, 6, 7, 890123).astimezone()
    sample = format_name(template, "client-x", t, t, 7)
    p = parse(template, sample)
    if not p or p[0] != "client-x" or (p[1] is not None and p[1] != 7):
        raise TemplateError("Das Namensschema ist nicht eindeutig lesbar.")
    if re.search(CHECKPOINT_RE + r"\Z", sample):
        raise TemplateError("Der Name darf nicht auf .checkpoint enden.")
    return template


# Erzeugen ------------------------------------------------------------------------

def _aware(t):
    return t if t.tzinfo else t.astimezone()


def _fmt_date(fmt, t):
    return "".join(DATE_TOKENS[val][1](t) if kind == "tok" else val
                   for kind, val in _date_parts(fmt or DEFAULT_DATE_FORMAT))


def format_name(template, client, start, end=None, counter=None):
    """Name nach Schema. start/end: datetime (ohne Zone = Ortszeit)."""
    start = _aware(start)
    end = _aware(end) if end else start
    out = []
    for p in parts(template):
        if p[0] == "lit":
            out.append(p[1])
            continue
        name, arg = p[1], p[2]
        if name == "clientname":
            out.append(client)
        elif name == "now":
            out.append(_fmt_date(arg, start.astimezone()))
        elif name == "utcnow":
            out.append(_fmt_date(arg, start.astimezone(dt.timezone.utc)))
        elif name == "end":
            out.append(_fmt_date(arg, end.astimezone()))
        elif name == "counter":
            out.append(f"{counter or 1:0{int(arg or 1)}d}")
    return "".join(out)


def unique_name(template, client, start, existing, end=None, counter=None, suffix=""):
    """Name; ist er belegt, mit +2, +3, … dahinter."""
    base = format_name(template, client, start, end, counter)
    if base + suffix not in existing:
        return base + suffix
    for i in range(2, 100000):
        name = f"{base}{DUP_SEP}{i}{suffix}"
        if name not in existing:
            return name
    raise RuntimeError("Kein freier Archivname gefunden.")


# Lesen -----------------------------------------------------------------------------

_regex_cache = {}


def _regex(template, clients):
    key = (template, tuple(clients) if clients else None)
    if key in _regex_cache:
        return _regex_cache[key]
    out, seen_counter = [], False
    for p in parts(template):
        if p[0] == "lit":
            out.append(re.escape(p[1]))
        elif p[1] == "clientname":
            alt = _alt(clients) if clients else CLIENT_NAME_RE
            out.append(f"(?P<client>{alt})")
        elif p[1] == "counter":
            out.append(r"(?P<counter>\d+)" if not seen_counter else r"\d+")
            seen_counter = True
        else:
            out.append("".join(DATE_TOKENS[v][2] if k == "tok" else re.escape(v)
                               for k, v in _date_parts(p[2])))
    rx = re.compile("".join(out) + rf"(?:{re.escape(DUP_SEP)}\d+)?(?P<cp>{CHECKPOINT_RE})?")
    _regex_cache[key] = rx
    return rx


def parse(template, name, clients=None):
    """Name -> (client, counter oder None, ist_checkpoint) oder None.

    Mit ``clients`` (bekannte Clientnamen) gewinnt bei Mehrdeutigkeit der längste.
    """
    m = _regex(template, clients).fullmatch(name)
    if not m:
        return None
    counter = m.groupdict().get("counter")
    return m["client"], int(counter) if counter else None, bool(m["cp"])


def owner(template, name, clients=None):
    """Client eines Archivs; bekannte Clients zuerst (längster gewinnt), sonst allgemein gelesen."""
    p = parse(template, name, clients) if clients else None
    if p is None:
        p = parse(template, name)
    return p[0] if p else None


def next_counter(template, client, names, clients=None):
    """Nächste laufende Nummer: höchste der fertigen Archive dieses Clients + 1."""
    best = 0
    for n in names:
        p = parse(template, n, clients)
        if p and p[0] == client and not p[2] and p[1]:
            best = max(best, p[1])
    return best + 1


def uses_counter(template):
    return any(p[0] == "var" and p[1] == "counter" for p in parts(template))


# Hilfe für die Oberfläche ---------------------------------------------------------

def help_table(now=None):
    t = _aware(now or dt.datetime.now())
    variables = [{"name": "{" + k + "}", "text": v[0], "example": v[1],
                  "value": "seoka-dev" if k == "clientname" else _example_var(v[1], t)}
                 for k, v in VARIABLES.items()]
    tokens = [{"token": k, "text": v[0], "value": v[1](t)} for k, v in DATE_TOKENS.items()]
    return {"variables": variables, "tokens": tokens,
            "notes": ["Text in eckigen Klammern im Datumsformat bleibt wörtlich: {now:YYYY-[KW]WW} → 2026-KW49.",
                      "Erlaubt sind außerhalb der Variablen nur A–Z, a–z, 0–9, Punkt, Minus und Unterstrich.",
                      "Ist ein Name schon vergeben (gleicher Zeitraum), hängt der Server +2, +3, … an.",
                      "Ändern benennt alle vorhandenen Archive um."]}


def _example_var(example, t):
    inner = example[1:-1]
    name, _, arg = inner.partition(":")
    if name == "counter":
        return f"{42:0{int(arg or 1)}d}"
    tt = t.astimezone(dt.timezone.utc) if name == "utcnow" else t.astimezone()
    return _fmt_date(arg, tt)


def preview(template, client="seoka-dev", now=None):
    t = _aware(now or dt.datetime.now())
    return format_name(validate(template), client, t, t, 42)
