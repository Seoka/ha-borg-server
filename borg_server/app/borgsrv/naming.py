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
from collections import namedtuple

from .i18n import tr, tr_later

DEFAULT_TEMPLATE = "{clientname}-{now:YYYY-MM-DD-HH-mm-ss}"
OLD_DEFAULT = "{clientname}-YYYY-MM-DD-HH-mm-ss"
DEFAULT_DATE_FORMAT = "YYYY-MM-DD-HH-mm-ss"
CHECKPOINT_RE = r"\.checkpoint(\.\d+)?"
CHECKPOINT_SUFFIX = re.compile(CHECKPOINT_RE + r"\Z")
CLIENT_NAME_RE = r"[a-z0-9][a-z0-9_-]{0,31}"
LITERAL_RE = re.compile(r"[A-Za-z0-9._-]")
DUPLICATE_SEPARATOR = "+"
MAX_TEMPLATE_LENGTH = 120

MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember"]
MONTHS_SHORT = ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"]
DAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
DAYS_SHORT = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]

DateToken = namedtuple("DateToken", "description render pattern")
Variable = namedtuple("Variable", "description example")
Literal = namedtuple("Literal", "text")
Placeholder = namedtuple("Placeholder", "name arg")
DateLiteral = namedtuple("DateLiteral", "text")
DateField = namedtuple("DateField", "token")


def _one_of(words):
    return "(?:" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + ")"


DATE_TOKENS = {
    "YYYY": DateToken(tr_later("Jahr, vierstellig"), lambda t: f"{t.year:04d}", r"\d{4}"),
    "YY": DateToken(tr_later("Jahr, zweistellig"), lambda t: f"{t.year % 100:02d}", r"\d{2}"),
    "Q": DateToken(tr_later("Quartal 1–4"), lambda t: str((t.month - 1) // 3 + 1), r"[1-4]"),
    "MMMM": DateToken(tr_later("Monatsname"), lambda t: MONTHS[t.month - 1], _one_of(MONTHS)),
    "MMM": DateToken(tr_later("Monatsname kurz"), lambda t: MONTHS_SHORT[t.month - 1], _one_of(MONTHS_SHORT)),
    "MM": DateToken(tr_later("Monat 01–12"), lambda t: f"{t.month:02d}", r"\d{2}"),
    "M": DateToken(tr_later("Monat 1–12"), lambda t: str(t.month), r"\d{1,2}"),
    "GGGG": DateToken(tr_later("Jahr der Kalenderwoche (ISO)"), lambda t: f"{t.isocalendar()[0]:04d}", r"\d{4}"),
    "WW": DateToken(tr_later("Kalenderwoche 01–53 (ISO)"), lambda t: f"{t.isocalendar()[1]:02d}", r"\d{2}"),
    "W": DateToken(tr_later("Kalenderwoche 1–53 (ISO)"), lambda t: str(t.isocalendar()[1]), r"\d{1,2}"),
    "DDDD": DateToken(tr_later("Tag im Jahr 001–366"), lambda t: f"{t.timetuple().tm_yday:03d}", r"\d{3}"),
    "DDD": DateToken(tr_later("Tag im Jahr 1–366"), lambda t: str(t.timetuple().tm_yday), r"\d{1,3}"),
    "DD": DateToken(tr_later("Tag 01–31"), lambda t: f"{t.day:02d}", r"\d{2}"),
    "D": DateToken(tr_later("Tag 1–31"), lambda t: str(t.day), r"\d{1,2}"),
    "dddd": DateToken(tr_later("Wochentag"), lambda t: DAYS[t.weekday()], _one_of(DAYS)),
    "ddd": DateToken(tr_later("Wochentag kurz"), lambda t: DAYS_SHORT[t.weekday()], _one_of(DAYS_SHORT)),
    "E": DateToken(tr_later("Wochentag 1–7 (Mo = 1)"), lambda t: str(t.isoweekday()), r"[1-7]"),
    "HH": DateToken(tr_later("Stunde 00–23"), lambda t: f"{t.hour:02d}", r"\d{2}"),
    "H": DateToken(tr_later("Stunde 0–23"), lambda t: str(t.hour), r"\d{1,2}"),
    "mm": DateToken(tr_later("Minute 00–59"), lambda t: f"{t.minute:02d}", r"\d{2}"),
    "m": DateToken(tr_later("Minute 0–59"), lambda t: str(t.minute), r"\d{1,2}"),
    "ss": DateToken(tr_later("Sekunde 00–59"), lambda t: f"{t.second:02d}", r"\d{2}"),
    "s": DateToken(tr_later("Sekunde 0–59"), lambda t: str(t.second), r"\d{1,2}"),
    "SSSSSS": DateToken(tr_later("Mikrosekunden"), lambda t: f"{t.microsecond:06d}", r"\d{6}"),
    "SSS": DateToken(tr_later("Millisekunden"), lambda t: f"{t.microsecond // 1000:03d}", r"\d{3}"),
    "SS": DateToken(tr_later("Hundertstel"), lambda t: f"{t.microsecond // 10000:02d}", r"\d{2}"),
    "S": DateToken(tr_later("Zehntel"), lambda t: str(t.microsecond // 100000), r"\d"),
    "X": DateToken(tr_later("Unix-Zeit in Sekunden"), lambda t: str(int(t.timestamp())), r"\d+"),
}
_TOKENS_LONGEST_FIRST = sorted(DATE_TOKENS, key=len, reverse=True)

VARIABLES = {
    "clientname": Variable(tr_later("Name des Clients (Pflicht, genau einmal)"), "{clientname}"),
    "now": Variable(tr_later("Startzeit des Backups, Ortszeit. Format nach dem Doppelpunkt, ohne Format {format}"), "{now:YYYY-MM-DD-HH-mm-ss}"),
    "utcnow": Variable(tr_later("Startzeit des Backups in UTC"), "{utcnow:YYYY-MM-DD-HH-mm-ss}"),
    "end": Variable(tr_later("Endzeit des Backups, Ortszeit"), "{end:HH-mm}"),
    "counter": Variable(tr_later("Laufende Nummer der Backups dieses Clients; {{counter:4}} = vierstellig mit Nullen"),
                        "{counter:4}"),
}
TIME_VARS = ("now", "utcnow", "end")


class TemplateError(ValueError):
    """Namensschema ist ungültig; die Meldung ist für den Nutzer gedacht."""


def is_checkpoint(name):
    """Endet der Archivname auf ``.checkpoint`` (abgebrochenes Backup)?"""
    return bool(CHECKPOINT_SUFFIX.search(name))


def _date_parts(fmt):
    out, i = [], 0
    while i < len(fmt):
        if fmt[i] == "[":
            end = fmt.find("]", i)
            if end < 0:
                raise TemplateError(tr("Im Datumsformat fehlt eine schließende ]."))
            out.extend(DateLiteral(c) for c in fmt[i + 1:end])
            i = end + 1
            continue
        token = next((t for t in _TOKENS_LONGEST_FIRST if fmt.startswith(t, i)), None)
        if token:
            out.append(DateField(token))
            i += len(token)
        else:
            out.append(DateLiteral(fmt[i]))
            i += 1
    return out


def _check_variable_argument(name, arg):
    if name in TIME_VARS:
        for part in _date_parts(arg or DEFAULT_DATE_FORMAT):
            if isinstance(part, DateLiteral) and not LITERAL_RE.match(part.text):
                raise TemplateError(tr("Zeichen „{char}“ ist im Datumsformat nicht erlaubt.", char=part.text))
    elif name == "counter":
        if arg and not re.fullmatch(r"[1-9]", arg):
            raise TemplateError(tr("{counter:N}: N ist die Stellenzahl 1–9."))
    elif arg:
        raise TemplateError(tr("{{{name}}} hat kein Format.", name=name))


def _placeholder_at(template, i):
    end = template.find("}", i)
    if end < 0:
        raise TemplateError(tr("Im Namensschema fehlt eine schließende }."))
    name, _, arg = template[i + 1:end].partition(":")
    if name not in VARIABLES:
        raise TemplateError(tr("Unbekannte Variable {{{name}}}. Erlaubt: {allowed}", name=name,
                               allowed=", ".join("{" + v + "}" for v in VARIABLES)))
    _check_variable_argument(name, arg)
    return Placeholder(name, arg), end + 1


def parts(template):
    """Schema in seine Teile zerlegen: ``Literal`` (ein Zeichen) und ``Placeholder`` (Variable mit Argument)."""
    out, i = [], 0
    while i < len(template):
        c = template[i]
        if c == "{":
            placeholder, i = _placeholder_at(template, i)
            out.append(placeholder)
            continue
        if c == "}":
            raise TemplateError(tr("Im Namensschema steht eine } ohne {."))
        if not LITERAL_RE.match(c):
            raise TemplateError(tr("Zeichen „{c}“ ist im Namensschema nicht erlaubt (nur A–Z, a–z, 0–9, . - _).", c=c))
        out.append(Literal(c))
        i += 1
    return out


def _check_variables(template_parts):
    names = [p.name for p in template_parts if isinstance(p, Placeholder)]
    if names.count("clientname") != 1:
        raise TemplateError(tr("Das Namensschema braucht genau einmal {clientname}."))
    if not any(n in TIME_VARS for n in names):
        raise TemplateError(tr("Das Namensschema braucht einen Zeitpunkt: {now:…}, {utcnow:…} oder {end:…}."))
    if names.count("counter") > 1:
        raise TemplateError(tr("{counter} darf nur einmal vorkommen."))


def _check_client_is_separated(template_parts):
    k = next(i for i, p in enumerate(template_parts) if p == Placeholder("clientname", ""))
    for neighbour in (k - 1, k + 1):
        if 0 <= neighbour < len(template_parts) and isinstance(template_parts[neighbour], Placeholder):
            raise TemplateError(tr("Zwischen {clientname} und der nächsten Variable muss ein Trennzeichen stehen."))


def _check_readable_back(template):
    t = dt.datetime(2026, 3, 4, 5, 6, 7, 890123).astimezone()
    sample = format_name(template, "client-x", t, t, 7)
    parsed = parse(template, sample)
    if not parsed or parsed[0] != "client-x" or (parsed[1] is not None and parsed[1] != 7):
        raise TemplateError(tr("Das Namensschema ist nicht eindeutig lesbar."))
    if is_checkpoint(sample):
        raise TemplateError(tr("Der Name darf nicht auf .checkpoint enden."))


def validate(template):
    """Schema prüfen (Syntax, Pflichtvariablen, eindeutig lesbar); liefert es bereinigt zurück."""
    template = (template or "").strip()
    if template == OLD_DEFAULT:
        template = DEFAULT_TEMPLATE
    if not template or len(template) > MAX_TEMPLATE_LENGTH:
        raise TemplateError(tr("Namensschema fehlt oder ist zu lang."))
    template_parts = parts(template)
    _check_variables(template_parts)
    _check_client_is_separated(template_parts)
    _check_readable_back(template)
    return template


def _aware(t):
    return t if t.tzinfo else t.astimezone()


def _format_date(fmt, t):
    return "".join(DATE_TOKENS[p.token].render(t) if isinstance(p, DateField) else p.text
                   for p in _date_parts(fmt or DEFAULT_DATE_FORMAT))


def _render_placeholder(placeholder, client, start, end, counter):
    name, arg = placeholder
    if name == "clientname":
        return client
    if name == "now":
        return _format_date(arg, start.astimezone())
    if name == "utcnow":
        return _format_date(arg, start.astimezone(dt.timezone.utc))
    if name == "end":
        return _format_date(arg, end.astimezone())
    return f"{counter or 1:0{int(arg or 1)}d}"


def format_name(template, client, start, end=None, counter=None):
    """Name nach Schema. start/end: datetime (ohne Zone = Ortszeit)."""
    start = _aware(start)
    end = _aware(end) if end else start
    return "".join(p.text if isinstance(p, Literal) else _render_placeholder(p, client, start, end, counter)
                   for p in parts(template))


def unique_name(template, client, start, existing, end=None, counter=None, suffix=""):
    """Name; ist er belegt, mit +2, +3, … dahinter."""
    base = format_name(template, client, start, end, counter)
    if base + suffix not in existing:
        return base + suffix
    for i in range(2, 100000):
        name = f"{base}{DUPLICATE_SEPARATOR}{i}{suffix}"
        if name not in existing:
            return name
    raise RuntimeError(tr("Kein freier Archivname gefunden."))


_regex_cache = {}


def _date_regex(fmt):
    return "".join(DATE_TOKENS[p.token].pattern if isinstance(p, DateField) else re.escape(p.text)
                   for p in _date_parts(fmt))


def _build_regex(template, clients):
    out, counter_seen = [], False
    for p in parts(template):
        if isinstance(p, Literal):
            out.append(re.escape(p.text))
        elif p.name == "clientname":
            out.append(f"(?P<client>{_one_of(clients) if clients else CLIENT_NAME_RE})")
        elif p.name == "counter":
            out.append(r"\d+" if counter_seen else r"(?P<counter>\d+)")
            counter_seen = True
        else:
            out.append(_date_regex(p.arg))
    return re.compile("".join(out) + rf"(?:{re.escape(DUPLICATE_SEPARATOR)}\d+)?(?P<cp>{CHECKPOINT_RE})?")


def _regex(template, clients):
    key = (template, tuple(clients) if clients else None)
    if key not in _regex_cache:
        _regex_cache[key] = _build_regex(template, clients)
    return _regex_cache[key]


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
    """Enthält das Schema ``{counter}``?"""
    return any(isinstance(p, Placeholder) and p.name == "counter" for p in parts(template))


def counter_for(template, client, names, clients=None):
    """Laufende Nummer für ein neues Archiv, oder None, wenn das Schema keine hat."""
    return next_counter(template, client, names, clients) if uses_counter(template) else None


def help_table(now=None):
    """Variablen, Datumskürzel und Hinweise für die Hilfe in der Oberfläche, mit Beispielwerten."""
    t = _aware(now or dt.datetime.now())
    variables = [{"name": "{" + k + "}", "text": tr(v.description, format=DEFAULT_DATE_FORMAT), "example": v.example,
                  "value": "seoka-dev" if k == "clientname" else _example_value(v.example, t)}
                 for k, v in VARIABLES.items()]
    tokens = [{"token": k, "text": tr(v.description), "value": v.render(t)} for k, v in DATE_TOKENS.items()]
    return {"variables": variables, "tokens": tokens,
            "notes": [tr("Text in eckigen Klammern im Datumsformat bleibt wörtlich: {now:YYYY-[KW]WW} → 2026-KW49."),
                      tr("Erlaubt sind außerhalb der Variablen nur A–Z, a–z, 0–9, Punkt, Minus und Unterstrich."),
                      tr("Ist ein Name schon vergeben (gleicher Zeitraum), hängt der Server +2, +3, … an."),
                      tr("Ändern benennt alle vorhandenen Archive um.")]}


def _example_value(example, t):
    name, _, arg = example[1:-1].partition(":")
    if name == "counter":
        return f"{42:0{int(arg or 1)}d}"
    local_or_utc = t.astimezone(dt.timezone.utc) if name == "utcnow" else t.astimezone()
    return _format_date(arg, local_or_utc)


def preview(template, client="seoka-dev", now=None):
    """Beispielname nach Schema (prüft das Schema dabei)."""
    t = _aware(now or dt.datetime.now())
    return format_name(validate(template), client, t, t, 42)
