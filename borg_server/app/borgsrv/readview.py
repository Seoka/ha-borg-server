# SPDX-License-Identifier: GPL-3.0-or-later
"""Das Repo ohne Sperre lesen, ohne es je zu „reparieren“ (läuft als borg).

borg selbst würde beim Öffnen ohne Sperre während eines laufenden Commits eines
anderen Schreibers den Index aus den Segmenten neu aufbauen und dabei dessen
unfertige Segmente löschen. Die ReadView wartet stattdessen und liest neu.
Genutzt vom Wächter (Puffermodus), von der Archivliste, der Belegung und den
lesenden borg-Befehlen (``borgro``).
"""

import os
import time

from borg.crypto.file_integrity import FileIntegrityError, IntegrityCheckedFile
from borg.hashindex import NSIndex
from borg.helpers.errors import Error
from borg.repository import Repository

from .i18n import tr

LOAD_ATTEMPTS = 600


class IndexUnreadable(Error):
    """Borg Server: {}"""


class _CommitInProgress(Exception):
    pass


class ReadView(Repository):
    """Repo ohne Sperre lesen: nie reparieren oder schreiben, bei laufendem Commit neu versuchen."""

    def check_transaction(self):
        """Statt den Index zu reparieren: neu versuchen, wenn gerade jemand committet."""
        if self.io.get_segments_transaction_id() != self.get_index_transaction_id():
            raise _CommitInProgress()

    def open_index(self, transaction_id, auto_recover=True):
        """Index nur lesen; ist er unvollständig oder beschädigt, neu versuchen statt neu aufzubauen."""
        if transaction_id is None:
            return NSIndex()
        path = os.path.join(self.path, "index.%d" % transaction_id)
        try:
            integrity = self._read_integrity(transaction_id, b"index")
            with IntegrityCheckedFile(path, write=False, integrity_data=integrity) as fd:
                return NSIndex.read(fd)
        except (ValueError, OSError, FileIntegrityError) as e:
            raise _CommitInProgress() from e

    def load(self):
        """Index einmal laden (und dabei warten, falls gerade jemand committet)."""
        for _ in range(LOAD_ATTEMPTS):
            try:
                self.index = self.open_index(self.get_transaction_id())
                return
            except _CommitInProgress:
                self.index = None
                time.sleep(1)
        raise IndexUnreadable(tr("Repo-Index nicht lesbar (wird gerade geschrieben?)."))

    def put(self, *a, **kw):
        """Gesperrt: die Lesesicht schreibt nie."""
        raise AssertionError(tr("Lesesicht ist schreibgeschützt."))

    def delete(self, *a, **kw):
        """Gesperrt: die Lesesicht schreibt nie."""
        raise AssertionError(tr("Lesesicht ist schreibgeschützt."))
