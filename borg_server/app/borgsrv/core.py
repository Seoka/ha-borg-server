# SPDX-License-Identifier: GPL-3.0-or-later
"""Kern-Schnittstelle: der eine Punkt, über den die Herkunftsarten (``sources``) mit der App sprechen.

Jedes Plugin bekommt beim Start ein ``Core``. Darüber liest und ändert es seine Clients, legt Archive
an, meldet Änderungen und fragt Adresse und Ports des Servers ab. Platte, Repo-Sperren, Zeitplan,
Wartung und Oberfläche bleiben im Kern.
"""

import contextlib
import os
import subprocess
import threading
from collections import namedtuple

from . import repo, supervisor, util
from .i18n import tr

COMPRESSION = "auto,zstd,3"
RawResponse = namedtuple("RawResponse", "body content_type")


class ValidationError(ValueError):
    """Eingabe ist ungültig; die Meldung ist für den Nutzer gedacht."""


class ApiError(Exception):
    """Fehler eines Aufrufs der Oberfläche mit HTTP-Status."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


@contextlib.contextmanager
def _free_turn():
    with repo.write_lock:
        yield


class Core:
    """Was Plugins vom Kern sehen. Die App füllt die Rückrufe; Tests können sie einzeln ersetzen."""

    def __init__(self, store, template=None, client_names=None, changed=None, repo_turn=None, disk_lock=None,
                 clients_changed=None, client_view=None):
        self.store = store
        self._template = template or (lambda: store.settings()["archive_template"])
        self._client_names = client_names or store.client_names
        self._changed = changed or (lambda: None)
        self._repo_turn = repo_turn or _free_turn
        self.disk_lock = disk_lock or threading.Lock()
        self._clients_changed = clients_changed or (lambda: None)
        self._client_view = client_view or (lambda client, secret=None: client)
        self.log = util.log

    def template(self):
        """Aktuelles Namensschema der Archive."""
        return self._template()

    def client_names(self):
        """Alle Clientnamen (zum eindeutigen Lesen der Archivnamen)."""
        return self._client_names()

    def clients(self, kind):
        """Alle Clients dieser Art."""
        return [c for c in self.store.clients() if (c.get("kind") or "ssh") == kind]

    def client(self, name, kind=None):
        """Client mit diesem Namen (und, wenn angegeben, dieser Art) oder None."""
        client = self.store.get(name)
        if client and kind and (client.get("kind") or "ssh") != kind:
            return None
        return client

    def existing_client(self, name, kind=None, message=None):
        """Wie ``client``, aber ohne Treffer ein Fehler für die Oberfläche (404 bzw. 400 bei falscher Art)."""
        client = self.store.get(name)
        if not client:
            raise ApiError(404, tr("Client nicht gefunden."))
        if kind and (client.get("kind") or "ssh") != kind:
            raise ApiError(400, message or tr("Client nicht gefunden."))
        return client

    def changed(self):
        """Etwas am Zustand hat sich geändert: Status neu einlesen und veröffentlichen."""
        self._changed()

    def clients_changed(self):
        """Clients wurden geändert: Zugänge neu schreiben, Dienste wecken, Status veröffentlichen."""
        self._clients_changed()

    def client_view(self, client, secret=None):
        """Client so, wie ihn die Oberfläche bekommt (mit Einrichtungshilfe)."""
        return self._client_view(client, secret)

    def repo_turn(self):
        """Kontext: Das Repo gehört diesem Plugin, bis der Block endet (wartet auf andere Schreiber)."""
        return self._repo_turn()

    @staticmethod
    def ready():
        """Platte eingehängt und Repo vorhanden?"""
        return util.is_mounted() and repo.exists()

    @staticmethod
    def work_dir(*parts):
        """Arbeitsordner auf der Platte (``.borgsrv/<parts>``), wird bei Bedarf angelegt."""
        return repo.workdir(*parts)

    @staticmethod
    def state_file(name):
        """Pfad einer Zustandsdatei des Plugins auf der Platte (gehört zum Repo)."""
        return os.path.join(repo.WORK, name)

    def lan_host(self):
        """Adresse, unter der Geräte im Heimnetz diesen Server erreichen."""
        return self.store.settings().get("client_host") or (supervisor.host_addresses() or ["<ha-adresse>"])[0]

    @staticmethod
    def lan_port(container_port):
        """Nach außen freigegebener Port zu einem Port im Container oder None."""
        return supervisor.lan_port(container_port)

    def create_archive(self, client_name, cwd, paths, comment, now, excludes=(), timeout=3600):
        """Dateien ``paths`` (relativ zu ``cwd``) als Archiv des Clients ins Repo schreiben; liefert den Namen.

        ``<ordner>/./<pfad>`` nimmt eine Datei von woanders auf und legt sie im Archiv als ``<pfad>`` ab.

        Der Aufrufer hält ``repo_turn``.
        """
        name = repo.new_archive_name(self.template(), client_name, self.client_names(), now)
        exclude_args = [arg for pattern in excludes for arg in ("--exclude", pattern)]
        cmd = ["su-exec", util.BORG_USER, "borg", "create", "--lock-wait", repo.LOCK_WAIT, "--compression", COMPRESSION,
               "--comment", comment, *exclude_args, f"{repo.REPO}::{name}", *paths]
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env={**os.environ, **util.borg_env()},
                           timeout=timeout)
        if r.returncode not in (0, 1):
            raise RuntimeError(f"borg create: {repo.short_error(r)}")
        return name

    @staticmethod
    def archives_changed():
        """Nach einem neuen Archiv: zwischengespeicherte Archivliste verwerfen."""
        repo.invalidate()
