# SPDX-License-Identifier: GPL-3.0-or-later
"""Vorlage für eine Herkunftsart (Plugin).

Eine Herkunftsart beschreibt, woher die Backups eines Clients kommen (Borg über SSH, Home Assistant,
Syncthing, Shelly, Fritzbox …). Sie hat zwei Teile:

* den Datensatz-Teil (Klassenmethoden, ohne laufende App): Felder prüfen, Ansicht für die Oberfläche,
  Konflikte mit anderen Clients;
* den Laufzeit-Teil (Instanz mit ``core``): Anlegen, Einrichtungshilfe, Löschen, Hintergrunddienst,
  Zustand, eigene Aufrufe der Oberfläche und eigene Download-Formate.

Mit dem Kern spricht ein Plugin nur über ``core.Core``.
"""

from collections import namedtuple

from ..i18n import tr, tr_later

Route = namedtuple("Route", "method pattern handler")
Download = namedtuple("Download", "suffix extension needs_space check build label secret_hint key_hint",
                      defaults=("", "", ""))
Download.__doc__ = """Eigenes Download-Format: Dateiendung, Platzbedarf je Archivgröße,
``check(archive)`` (wirft bei unpassendem Archiv), ``build(archive, tmp, out, extract)`` (liefert ein
Geheimnis wie einen neuen Schlüssel oder None; ``extract(*muster)`` packt das Archiv oder nur passende
Pfade nach ``tmp``), Text in der Auswahl und Hinweis zum Geheimnis. Mit ``key_hint`` (Text im
Eingabefeld) kann man einen eigenen Schlüssel eingeben; ``build`` bekommt ihn als letztes Argument."""


def _text(text):
    return tr(text) if text else text


class Source:
    """Grundgerüst einer Herkunftsart; jede Methode hat einen Standard, der „nichts Besonderes“ heißt."""

    kind = ""
    label = ""
    display_label = ""
    option_label = ""
    add_label = ""
    badge = None
    add_text = ""
    name_placeholder = tr_later("z. B. seoka")
    own_retention = False
    shows_allowed = True
    new_client = {}
    name_prefix = ""
    stores_kind = True
    foreign_fields = ("public_key",)
    hidden_fields = ()
    detects_address = False
    no_key_message = tr_later("Nur Clients mit SSH haben einen Schlüssel.")
    container_port = None
    port_route = None
    port_state_key = None
    port_purpose = ""
    port_missing = ""
    port_example = None
    port_question = ""
    port_after = ""
    port_note = ""
    port_lost = ""
    status_key = None
    settings_defaults = {}
    downloads = {}

    def __init__(self, core):
        self.core = core

    @classmethod
    def builtin_clients(cls):
        """Clients, die es immer gibt (z. B. das eigene Home Assistant)."""
        return []

    @classmethod
    def reserved_names(cls):
        """Namen, die kein neuer Client bekommen darf."""
        return ()

    @classmethod
    def validate(cls, client, existing):
        """Felder dieser Art prüfen und den Datensatz ergänzen; gemeinsame Felder prüft der Kern."""
        return client

    @classmethod
    def check_conflicts(cls, client, others):
        """Fehler (``store.ValidationError``), wenn ``client`` mit einem anderen Client kollidiert."""

    @classmethod
    def public_fields(cls, client):
        """Zusätzliche Felder dieser Art für die Oberfläche."""
        return {}

    @classmethod
    def allows_range(cls, text):
        """Darf „Erlaubt von“ diesen Text ungeprüft übernehmen (z. B. sshd-Muster)?"""
        return False

    @classmethod
    def display_title(cls, client):
        """Anzeigename, wenn der Client keinen eigenen hat (None: technischer Name)."""
        return None

    @classmethod
    def on_saving(cls, client, data):
        """Beim Speichern: Daten außerhalb des Datensatzes (z. B. im Tresor) nachziehen."""

    @classmethod
    def on_removing(cls, client):
        """Beim Entfernen: Daten außerhalb des Datensatzes löschen."""

    @classmethod
    def validate_settings(cls, settings, data):
        """Eigene Einstellungen (``settings_defaults``) aus ``data`` prüfen und in ``settings`` übernehmen."""

    def describe(self):
        """Beschreibung der Art für die Oberfläche: Namen, Texte, Port und eigene Download-Formate."""
        port = None
        if self.container_port:
            port = {"route": self.port_route, "state_key": self.port_state_key, "example": self.port_example,
                    "question": _text(self.port_question), "after": _text(self.port_after),
                    "note": _text(self.port_note), "missing": _text(self.port_lost)}
        label = _text(self.display_label or self.label)
        return {"kind": self.kind, "label": label, "option_label": _text(self.option_label) or label,
                "add_label": _text(self.add_label) or label,
                "badge": _text(self.badge), "add_text": _text(self.add_text), "name_prefix": self.name_prefix,
                "name_placeholder": _text(self.name_placeholder), "own_retention": self.own_retention,
                "shows_allowed": self.shows_allowed, "detects_address": self.detects_address,
                "new_client": dict(self.new_client), "port": port,
                "downloads": [{"format": fmt, "label": _text(d.label), "secret_hint": _text(d.secret_hint),
                               "key_hint": _text(d.key_hint)}
                              for fmt, d in self.downloads.items()]}
    def can_create(self):
        """Fehlertext, wenn sich gerade kein Client dieser Art anlegen lässt, sonst None."""
        if self.container_port and not self.core.lan_port(self.container_port):
            return tr(self.port_missing)
        return None

    def on_updated(self, before, client):
        """Nach dem Bearbeiten eines Clients."""

    def on_created(self, client):
        """Nach dem Anlegen: Geheimnis, das nur jetzt sichtbar ist (Token, Kennwort), oder None."""
        return None

    def created_message(self, client):
        """Protokollzeile nach dem Anlegen."""
        return tr("{label}-Client '{name}' angelegt.", label=tr(self.label), name=client['name'])

    def setup_info(self, client, secret=None):
        """Einrichtungshilfe für die Oberfläche."""
        return {}

    def on_deleted(self, client):
        """Nach dem Entfernen aufräumen; liefert eine Protokollzeile oder None."""
        return None

    def prepare(self):
        """Beim Start vor den Hintergrunddiensten: Migrationen, eigene Server, Ankündigungen."""

    def ensure_secrets(self):
        """Eigene Geheimnisse anlegen, falls sie fehlen (Tresor ist offen)."""

    def secrets_changed(self):
        """Der Tresor wurde getauscht oder neu angelegt: Dienste mit den neuen Geheimnissen neu starten."""

    def apply(self, mounted):
        """Zugänge an die Clients angleichen (``mounted``: Platte und Repo bereit)."""

    def refresh(self):
        """Eigenen Zustand neu einlesen (beim Status-Abruf)."""

    def client_status(self, client, entry):
        """Zustand eines Clients für Oberfläche und MQTT ergänzen; True, wenn der Puffer des Kerns nicht zählt."""
        return False

    def start(self, stopping):
        """Hintergrunddienst starten (endet mit ``stopping``)."""

    def stop(self):
        """Hintergrunddienst anhalten, z. B. vor dem Aushängen der Platte."""

    def wake(self):
        """Hintergrunddienst sofort einen Durchlauf machen lassen."""

    def errors(self):
        """Fehler je Clientname (für Zustand und MQTT)."""
        return {}

    def view(self):
        """Zustand für die Oberfläche (unter ``status_key``)."""
        return None

    def routes(self):
        """Eigene Aufrufe der Oberfläche als ``Route``; Handler bekommen den Request."""
        return ()

    def describe_archive(self, archive):
        """Zusätzliche Angaben zu einem Archiv dieser Art für die Archivliste."""
        return {}
