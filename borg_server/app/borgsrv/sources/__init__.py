# SPDX-License-Identifier: GPL-3.0-or-later
"""Herkunftsarten der Backups als Plugins.

Jede Art ist ein Unterpaket mit einer ``Source``-Klasse (siehe ``base``). Sie spricht mit dem Rest
der App nur über ``core.Core``. Eine neue Art: Unterpaket anlegen und hier in ``CLASSES`` eintragen.
"""

from .base import Download, Route, Source
from .fritzbox import FritzboxSource
from .homeassistant import HomeAssistantSource
from .shelly import ShellySource
from .ssh import SshSource
from .syncthing import SyncthingSource

CLASSES = (SshSource, HomeAssistantSource, SyncthingSource, ShellySource, FritzboxSource)
DEFAULT = SshSource
KINDS = tuple(cls.kind for cls in CLASSES)

__all__ = ["CLASSES", "DEFAULT", "KINDS", "Download", "Route", "Source", "Sources", "class_for", "kind_of",
           "source_class"]


def kind_of(client):
    """Art eines Clients (ältere SSH-Clients haben keine)."""
    return client.get("kind") or DEFAULT.kind


def source_class(kind):
    """Plugin-Klasse zu einer Art oder None."""
    return next((cls for cls in CLASSES if cls.kind == kind), None)


def class_for(client):
    """Plugin-Klasse eines Clients."""
    return source_class(kind_of(client)) or DEFAULT


class Sources:
    """Alle Plugins mit laufender App (eine Instanz je Art)."""

    def __init__(self, core):
        self.items = [cls(core) for cls in CLASSES]

    def __iter__(self):
        return iter(self.items)

    def get(self, kind):
        """Plugin einer Art oder None."""
        return next((s for s in self.items if s.kind == kind), None)

    def for_client(self, client):
        """Plugin eines Clients."""
        return self.get(kind_of(client)) or self.get(DEFAULT.kind)

    def prepare(self):
        """``prepare`` aller Plugins."""
        for source in self.items:
            source.prepare()

    def start(self, stopping):
        """Hintergrunddienste aller Plugins starten."""
        for source in self.items:
            source.start(stopping)

    def stop(self):
        """Hintergrunddienste aller Plugins anhalten."""
        for source in self.items:
            source.stop()

    def wake(self):
        """Alle Hintergrunddienste einen Durchlauf machen lassen."""
        for source in self.items:
            source.wake()

    def ensure_secrets(self):
        """Fehlende Geheimnisse aller Plugins anlegen."""
        for source in self.items:
            source.ensure_secrets()

    def secrets_changed(self):
        """Alle Plugins mit den neuen Geheimnissen neu starten lassen."""
        for source in self.items:
            source.secrets_changed()

    def apply(self, mounted):
        """Zugänge aller Plugins an die Clients angleichen."""
        for source in self.items:
            source.apply(mounted)

    def refresh(self):
        """Zustand aller Plugins neu einlesen."""
        for source in self.items:
            source.refresh()

    def errors(self):
        """Fehler je Clientname aus allen Plugins."""
        out = {}
        for source in self.items:
            out.update(source.errors())
        return out

    def views(self):
        """Zustand aller Plugins für die Oberfläche (Schlüssel ``status_key``)."""
        return {s.status_key: s.view() for s in self.items if s.status_key}

    def client_status(self, client, entry):
        """Zustand eines Clients vom Plugin ergänzen lassen; True, wenn der Puffer des Kerns nicht zählt."""
        return self.for_client(client).client_status(client, entry)

    def routes(self):
        """Eigene Aufrufe der Oberfläche aller Plugins."""
        return [route for s in self.items for route in s.routes()]

    def with_port(self):
        """Plugins, die einen eigenen Port nach außen brauchen."""
        return [s for s in self.items if s.container_port]

    def describe_archive(self, archive):
        """Zusätzliche Angaben aller Plugins zu einem Archiv."""
        out = {}
        for source in self.items:
            out.update(source.describe_archive(archive))
        return out
