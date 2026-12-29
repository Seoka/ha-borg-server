# SPDX-License-Identifier: GPL-3.0-or-later
"""Protobuf-Nachrichten ohne Schema lesen: Felder mit Nummer und Inhalt (für WhatsApp- und Signal-Backups)."""


def varint(data, pos):
    """Zahl ab ``pos`` lesen; Ergebnis: (Wert, Position dahinter)."""
    value = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7


def fields(data, pos=0, end=None):
    """Felder zwischen ``pos`` und ``end``: (Nummer, Anfang des Inhalts, Ende). ValueError bei unlesbaren Daten."""
    end = len(data) if end is None else end
    while pos < end:
        tag, pos = varint(data, pos)
        wire = tag & 7
        if wire == 0:
            _, following = varint(data, pos)
        elif wire == 2:
            length, pos = varint(data, pos)
            following = pos + length
        elif wire in (1, 5):
            following = pos + (8 if wire == 1 else 4)
        else:
            raise ValueError("wire type")
        if following > end:
            raise ValueError("length")
        yield tag >> 3, pos, following
        pos = following


class Message:
    """Nachricht mit Zugriff über Feldnummern; fehlende Felder sind leer, 0 bzw. eine leere Nachricht."""

    def __init__(self, data=b""):
        self._values = {}
        for number, start, end in fields(data):
            self._values.setdefault(number, []).append(data[start:end])

    def __contains__(self, number):
        return number in self._values

    def bytes(self, number):
        """Inhalt des Felds als Bytes."""
        return self._values.get(number, [b""])[-1]

    def text(self, number):
        """Inhalt des Felds als Text."""
        return self.bytes(number).decode("utf-8", "replace")

    def number(self, number):
        """Inhalt des Felds als Zahl."""
        raw = self.bytes(number)
        return varint(raw, 0)[0] if raw else 0

    def message(self, *path):
        """Verschachtelte Nachricht entlang der Feldnummern ``path``."""
        found = self
        for number in path:
            found = Message(found.bytes(number))
        return found

    def messages(self, number):
        """Alle Nachrichten eines wiederholten Felds."""
        return [Message(raw) for raw in self._values.get(number, [])]
