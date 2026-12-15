# SPDX-License-Identifier: GPL-3.0-or-later
"""Kennwörter eines Fritzbox-Clients: Mail-Kennwort für den Push-Service (nur als Hash im Client) und
Kennwort der Sicherungsdateien (nur im Tresor)."""

import secrets

from ... import core, vault
from ...i18n import tr

EXPORT_PASSWORDS_SECRET = "fritzbox_passwords.json"
MAIL_PASSWORD_LENGTH = 24
MAIL_PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
FORGET = "-"


def new_mail_password():
    """Zufälliges Kennwort für den Push-Service einer Fritzbox (ohne leicht verwechselbare Zeichen)."""
    return "".join(secrets.choice(MAIL_PASSWORD_ALPHABET) for _ in range(MAIL_PASSWORD_LENGTH))


def export_password(name):
    """Kennwort der Sicherungsdateien einer Fritzbox (aus dem Tresor) oder ""."""
    return vault.read_json(EXPORT_PASSWORDS_SECRET, {}).get(name, "")


def remember_export_password(name, password):
    """Kennwort der Sicherungsdateien merken; leer lässt es, wie es ist, ``FORGET`` löscht es."""
    passwords = vault.read_json(EXPORT_PASSWORDS_SECRET, {})
    password = str(password or "")
    if password == FORGET:
        if passwords.pop(name, None) is None:
            return
    elif not password or passwords.get(name) == password:
        return
    else:
        if len(password) > 128 or any(ord(ch) < 32 for ch in password):
            raise core.ValidationError(tr("Kennwort der Sicherungsdatei: höchstens 128 Zeichen, keine Steuerzeichen."))
        passwords[name] = password
    vault.write_json(EXPORT_PASSWORDS_SECRET, passwords)
