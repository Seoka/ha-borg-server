# SPDX-License-Identifier: GPL-3.0-or-later
"""Herkunftsart Shelly: die App fragt Shellys im Heimnetz selbst ab und sichert ihre Einstellungen.

Module: ``shelly`` (Gespräch mit dem Gerät), ``shellybackup`` (Ablauf der Sicherung), ``options``
(Einstellungen eines Shelly-Clients).
"""

import os
import shutil

from ... import store, supervisor, util
from ...core import ApiError
from ...i18n import tr, tr_later
from ..base import Download, Route, Source
from . import options, shelly, shellybackup


def _check_shelly_download(archive):
    if not str(archive.get("client") or "").startswith(options.PREFIX):
        raise store.ValidationError(tr("Als Shelly-Backup lassen sich nur Archive von Shellys herunterladen."))


def _build_shelly_download(archive, tmp, out, extract):
    extract()
    source = os.path.join(tmp, shellybackup.BACKUP_DIR)
    if os.path.isdir(source):
        info = util.read_json(os.path.join(tmp, "backup-info.json"), {})
        shellybackup.pack_backup(source, info.get("zip_entries") or [], out)
    elif os.path.isfile(os.path.join(tmp, "backup.zip")):
        shutil.copyfile(os.path.join(tmp, "backup.zip"), out)
    else:
        raise store.ValidationError(tr("Dieses Archiv enthält kein volles Backup des Shellys (nur Einstellungen)."))


class ShellySource(Source):
    """Shellys im Heimnetz; nichts auf dem Gerät einzurichten."""

    kind = "shelly"
    label = tr_later("Shelly")
    option_label = tr_later("Shelly (Gen2 und neuer, im Heimnetz)")
    add_label = tr_later("Shelly (Heimnetz)")
    badge = tr_later("Shelly")
    add_text = (tr_later("Ein Shelly im Heimnetz: Die App holt jeden Tag seine Einstellungen und im Zeitfenster das volle "
                "Backup. Mehrere auf einmal: Einstellungen → Shellys suchen."))
    name_placeholder = tr_later("z. B. kueche-schalter (wird zu shelly-…)")
    shows_allowed = False
    name_prefix = options.PREFIX
    status_key = "shelly"
    settings_defaults = {"shelly_range": ""}
    downloads = {
        "shelly": Download("-shelly-backup", "zip", 2, _check_shelly_download, _build_shelly_download,
                           tr_later("Shelly-Backup (.zip, zum Wiederherstellen)")),
    }

    def __init__(self, core):
        super().__init__(core)
        self.worker = shellybackup.Shellys(core)

    @classmethod
    def validate(cls, client, existing):
        """Adresse, Zeitfenster und Neustart-Bedingungen prüfen."""
        client["address"], client["port"] = options.validated_address(client.get("address"), client.get("port"))
        for field in ("full_backup_from", "full_backup_to"):
            client[field] = options.validated_time(client.get(field) or options.DEFAULTS[field])
        if client["full_backup_from"] == client["full_backup_to"]:
            raise store.ValidationError(tr("Zeitfenster: „von“ und „bis“ dürfen nicht gleich sein."))
        client["reboot_allowed"] = client.get("reboot_allowed") is not False
        client["reboot_only_when_off"] = client.get("reboot_only_when_off") is not False
        client["reboot_max_watts"] = options.validated_watts(
            client.get("reboot_max_watts", options.DEFAULTS["reboot_max_watts"]))
        return client

    @classmethod
    def check_conflicts(cls, client, others):
        """Eine Adresse gehört zu genau einem Shelly-Client."""
        owner = next((x["name"] for x in others if x.get("kind") == cls.kind
                      and options.endpoint(x) == options.endpoint(client)), None)
        if owner:
            raise store.ValidationError(tr("Diese Adresse gehört schon zu „{owner}“.", owner=owner))

    @classmethod
    def public_fields(cls, client):
        """Zeitfenster, Neustart-Bedingungen, Adresse und Port."""
        host, port = options.host_port(client)
        return {**options.options(client), "address": host, "port": port, "endpoint": options.endpoint(client)}

    @classmethod
    def validate_settings(cls, settings, data):
        """Suchbereich für Shellys prüfen (leer = ganzes Heimnetz)."""
        settings.pop("shelly_time", None)
        address_range = str(data.get("shelly_range", settings["shelly_range"]) or "").strip()
        try:
            shelly.addresses_in_range(address_range)
        except ValueError as e:
            raise store.ValidationError(str(e)) from e
        settings["shelly_range"] = address_range

    def created_message(self, client):
        """Protokollzeile mit Adresse."""
        return tr("Shelly-Client '{name}' angelegt ({address}).", name=client['name'], address=client['address'])

    def setup_info(self, client, secret=None):
        """Was die App mit einer Shelly macht: nichts auf der Shelly einzurichten."""
        values = options.options(client)
        lines = [
            tr("Auf dem Shelly ist nichts einzurichten. Die App fragt ihn unter http://{endpoint}/rpc ab.", endpoint=options.endpoint(client)),
            tr("Jeden Tag ab {full_backup_from}: Einstellungen, Skripte, Zeitpläne, Webhooks und KVS (ohne Neustart).", full_backup_from=values['full_backup_from']),
            tr("Zwischen {start} und {end}: {rule}", start=values['full_backup_from'], end=values['full_backup_to'],
               rule=options.full_backup_rule(values)),
        ]
        return {"script": "\n".join(lines)}

    def on_deleted(self, client):
        """Letzten Stand der Shelly löschen (die Archive bleiben)."""
        if util.is_mounted() and shellybackup.remove_work_dir(client["name"]):
            return tr("[{name}] Letzter Stand der Shelly gelöscht.", name=client['name'])
        return None

    def start(self, stopping):
        """Fällige Shellys im Hintergrund sichern."""
        self.worker.start(stopping)

    def wake(self):
        """Sofort einen Durchlauf machen."""
        self.worker.wake.set()

    def errors(self):
        """Fehler je Shelly-Client."""
        return self.worker.errors()

    def view(self):
        """Läuft gerade, je Client Modell, Vollsicherung, Hinweise, Fehler."""
        return self.worker.view()

    def addresses(self):
        """Adresse (wie ``options.endpoint``) -> Client-Name aller Shelly-Clients."""
        return {options.endpoint(c): c["name"] for c in self.core.clients(self.kind)}

    def routes(self):
        """Jetzt sichern und Heimnetz nach Shellys durchsuchen."""
        return (
            Route("POST", ("clients", "*", "shelly-now"), self._back_up_now),
            Route("POST", ("shelly", "scan"), self._scan),
        )

    def _back_up_now(self, request):
        name = request.params[0]
        self.core.existing_client(name, self.kind, tr("Nur Shelly-Clients."))
        self.worker.request(name)
        return {"ok": True}

    def _scan(self, request):
        text = str(request.body.get("range") or self.core.store.settings().get("shelly_range") or "").strip()
        whole_network = not text
        if whole_network:
            text = supervisor.home_network() or ""
        if not text:
            raise ApiError(400, tr("Heimnetz nicht erkannt. Bitte einen Bereich angeben, z. B. 192.168.178.70-89."))
        try:
            addresses = shelly.addresses_in_range(text)
        except ValueError as e:
            raise ApiError(400, str(e)) from e
        known = self.addresses()
        found = shelly.scan(addresses)
        for device in found:
            device["client"] = known.get(device["address"])
        return {"range": text, "whole_network": whole_network, "searched": len(addresses), "found": found}
