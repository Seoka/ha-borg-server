# SPDX-License-Identifier: GPL-3.0-or-later
"""Herkunftsart Fritzbox: die Box schickt ihre Sicherung per Push-Service-Mail an den Briefkasten der App.

Module: ``fritzmail`` (SMTP-Empfänger und Archivieren), ``fritzexport`` (Sicherungsdatei ent- und
verschlüsseln), ``passwords`` (Mail-Kennwort und Kennwort der Sicherungsdatei).
"""

import os

from ... import store, util
from ...i18n import tr, tr_later
from ..base import Download, Route, Source
from . import fritzexport, fritzmail, passwords


def _check_fritzbox_download(archive):
    if not str(archive.get("client") or "").startswith(FritzboxSource.name_prefix):
        raise store.ValidationError(tr("Mit neuem Kennwort lassen sich nur Sicherungen von Fritzboxen herunterladen."))


def _build_fritzbox_download(archive, tmp, out, extract):
    extract()
    names = sorted(f[:-len(fritzexport.TEMPLATE_SUFFIX)] for f in os.listdir(tmp)
                   if f.endswith(fritzexport.TEMPLATE_SUFFIX))
    if not names:
        raise store.ValidationError(tr("Diese Sicherung liegt verschlüsselt im Archiv (kein Kennwort hinterlegt oder "
                                    "Entschlüsseln aus); sie lässt sich so, wie sie ist, als zip oder tar.gz laden."))
    template, values = fritzexport.load_decrypted(tmp, names[0])
    password = fritzexport.new_password()
    with open(out, "wb") as f:
        f.write(fritzexport.with_new_password(template, values, password))
    return password


class FritzboxSource(Source):
    """FRITZ!Boxen, die ihre Einstellungen per Mail schicken."""

    kind = "fritzbox"
    label = tr_later("Fritzbox")
    option_label = tr_later("Fritzbox (schickt ihre Sicherung per Push-Service-Mail)")
    add_label = tr_later("Fritzbox (Push-Service)")
    badge = tr_later("Fritzbox")
    add_text = (tr_later("Eine Fritzbox schickt ihre Einstellungen per Push-Service-Mail hierher, vor jedem FRITZ!OS-Update und "
                "vor dem Zurücksetzen. Die App legt jede Sicherung als Archiv ab."))
    name_placeholder = tr_later("z. B. 7520 (wird zu fritzbox-…)")
    new_client = {"overdue_hours": 0, "retention": "alle"}
    port_example = 2525
    port_question = tr_later("für Fritzbox-Mails")
    port_after = tr_later("In bereits eingerichteten Fritzboxen beim Push-Service den SMTP-Server anpassen.")
    port_note = tr_later("Dafür braucht die App einen Port im LAN, an den die Fritzbox ihre Mails schickt (z. B. 2525).")
    port_lost = (tr_later("Kein Port für Fritzbox-Mails festgelegt: die Fritzbox erreicht die App nicht. Unter „Client "
                 "hinzufügen“ → Fritzbox festlegen."))
    name_prefix = "fritzbox-"
    container_port = fritzmail.CONTAINER_PORT
    port_route = "mail-port"
    port_state_key = "mail_port"
    port_purpose = "Fritzbox-Sicherungen per Mail"
    port_missing = tr_later("Für Fritzboxen erst den Port festlegen (Client hinzufügen → Fritzbox).")
    hidden_fields = ("mail_password_hash",)
    status_key = "fritzbox"
    downloads = {
        "fritzbox": Download("-neues-kennwort", "export", 2, _check_fritzbox_download, _build_fritzbox_download,
                             tr_later("Fritzbox-Sicherung mit neuem Kennwort (.export, zum Einspielen)"),
                             tr_later("Neues Kennwort der Sicherungsdatei. Beim Einspielen in der Fritzbox (System → "
                             "Sicherung → Wiederherstellen) eingeben. Es wird nur jetzt angezeigt:")),
    }

    def __init__(self, core):
        super().__init__(core)
        self.mailbox = fritzmail.Mailbox(core)

    @classmethod
    def validate(cls, client, existing):
        """Mail-Kennwort behalten, Schalter „entschlüsselt ablegen“; das Kennwort der Datei geht in den Tresor."""
        if existing and existing.get("mail_password_hash"):
            client["mail_password_hash"] = existing["mail_password_hash"]
        client["store_decrypted"] = bool(client.get("store_decrypted"))
        client.pop("export_password", None)
        return client

    @classmethod
    def public_fields(cls, client):
        """Ob Mail-Kennwort und Kennwort der Sicherungsdatei gesetzt sind."""
        return {"has_password": bool(client.get("mail_password_hash")),
                "export_password_set": bool(passwords.export_password(client["name"]))}

    @classmethod
    def on_saving(cls, client, data):
        """Kennwort der Sicherungsdatei (falls eingegeben) im Tresor merken."""
        passwords.remember_export_password(client["name"], data.get("export_password"))

    @classmethod
    def on_removing(cls, client):
        """Kennwort der Sicherungsdatei aus dem Tresor löschen."""
        passwords.remember_export_password(client["name"], passwords.FORGET)

    def new_mail_password(self, name):
        """Neues Kennwort für einen Fritzbox-Client (das alte gilt danach nicht mehr); liefert es im Klartext."""
        password = passwords.new_mail_password()
        changed = self.core.store.modify(name, lambda c: {**c, "mail_password_hash": store.hash_token(password)},
                                         self.kind)
        if changed is None:
            raise store.ValidationError(tr("„{name}“ ist kein Fritzbox-Client.", name=name))
        return password

    def on_created(self, client):
        """Neue Fritzbox bekommt gleich ihr Mail-Kennwort."""
        return self.new_mail_password(client["name"])

    def setup_info(self, client, secret=None):
        """Einrichtung des Push-Service: Absender-Daten und (nur direkt nach dem Erzeugen) das Kennwort."""
        port = self.core.lan_port(fritzmail.CONTAINER_PORT)
        server = f"{self.core.lan_host()}:{port}" if port else tr("<erst den Port festlegen>")
        address = f"{client['name']}@borg-server.lan"
        script = tr(
            "In der Fritzbox, die gesichert werden soll:\n"
            "1. System → Push Service → Absender:\n"
            "   E-Mail-Adresse:  {address}\n"
            "   Benutzername:    {user}\n"
            "   Kennwort:        {password}\n"
            "   SMTP-Server:     {server}\n"
            "   „Dieser Server unterstützt eine sichere Verbindung (SSL)“: aus\n"
            "   Übernehmen: Die Box schickt eine Testmail, sie erscheint hier in der Übersicht beim Client.\n"
            "2. System → Push Service → „Einstellungen sichern“ einschalten:\n"
            "   Empfänger:       {address}\n"
            "   Kennwort für die Sicherungsdatei vergeben und im Passwortmanager ablegen\n"
            "   (ohne dieses Kennwort lässt sich die Sicherung nicht wieder einspielen).\n"
            "Ab dann schickt die Box ihre Einstellungen vor jedem FRITZ!OS-Update und vor dem Zurücksetzen hierher.",
            address=address, user=client["name"], server=server,
            password=secret or tr("<nur direkt nach dem Erzeugen sichtbar; sonst „Neues Kennwort“>"))
        return {"script": script, "password": secret, "server": server, "address": address}

    def on_deleted(self, client):
        """Noch nicht archivierte Lieferungen löschen (die Archive bleiben)."""
        if util.is_mounted() and fritzmail.remove_work_dir(client["name"]):
            return tr("[{name}] Noch nicht archivierte Fritzbox-Sicherungen gelöscht.", name=client['name'])
        return None

    def start(self, stopping):
        """Briefkasten öffnen und Lieferungen im Hintergrund archivieren."""
        self.mailbox.start(stopping)

    def wake(self):
        """Sofort einen Durchlauf machen."""
        self.mailbox.wake.set()

    def errors(self):
        """Fehler je Fritzbox-Client."""
        return self.mailbox.errors()

    def view(self):
        """Je Client letzte Mail, letztes Archiv, wartende Lieferungen, Fehler."""
        return self.mailbox.view()

    def routes(self):
        """Neues Mail-Kennwort."""
        return (Route("POST", ("clients", "*", "mail-password"), self._new_mail_password),)

    def _new_mail_password(self, request):
        name = request.params[0]
        self.core.existing_client(name, self.kind, tr("Nur Fritzbox-Clients haben ein Mail-Kennwort."))
        password = self.new_mail_password(name)
        util.log.info(f"Neues Mail-Kennwort für Fritzbox-Client '{name}' erzeugt (das alte gilt nicht mehr).")
        return self.core.client_view(self.core.client(name), password)
