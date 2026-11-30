"""Clients und Einstellungen, gespeichert in /data (nicht in den App-Optionen).

/data gehört der App und ist in ihren Home-Assistant-Backups enthalten.
"""

import os
import re
import subprocess
import tempfile
import threading

from . import util

CLIENTS_FILE = os.path.join(util.DATA_DIR, "clients.json")
SETTINGS_FILE = os.path.join(util.DATA_DIR, "settings.json")
AUTH_FILE = os.environ.get("AUTH_FILE", "/etc/ssh/authorized_keys/borg")

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
KEY_RE = re.compile(
    r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com) "
    r"[A-Za-z0-9+/=]+( [^\"\n\r]*)?$"
)
QUOTA_RE = re.compile(r"^[0-9]+[MGT]$")
FROM_RE = re.compile(r"^[0-9A-Fa-f.:/,*]+$")
WITHIN_RE = re.compile(r"^[0-9]+[Hdwmy]$")
CHECK_VALUES = ("never", "daily", "mon", "tue", "wed", "thu", "fri", "sat", "sun")
KEEP_KEYS = ("hourly", "daily", "weekly", "monthly", "yearly")

# Aufbewahrung: None = der Client räumt selbst auf, die App pruned nicht
PRESETS = {
    "client": None,
    "standard": {"daily": 7, "weekly": 4, "monthly": 12},
    "lang": {"daily": 14, "weekly": 8, "monthly": 24, "yearly": 5},
    "custom": {},
}

DEFAULT_CLIENT = {
    "append_only": True,
    "retention": "standard",
    "keep": {},
    "keep_within": "",
    "prune_glob": "",
    "compact": True,
    "check": "sun",
    "check_data": False,
    "overdue_hours": 26,
    "storage_quota": "",
    "allowed_from": "",
    "passphrase": "",
}

DEFAULT_SETTINGS = {"client_host": ""}


class ValidationError(ValueError):
    pass


def _key_ok(key):
    if not KEY_RE.match(key):
        return False
    with tempfile.NamedTemporaryFile("w", suffix=".pub") as f:
        f.write(key + "\n")
        f.flush()
        return subprocess.run(["ssh-keygen", "-l", "-f", f.name], capture_output=True).returncode == 0


def fingerprint(key):
    with tempfile.NamedTemporaryFile("w", suffix=".pub") as f:
        f.write(key + "\n")
        f.flush()
        out = subprocess.run(["ssh-keygen", "-l", "-f", f.name], capture_output=True, text=True).stdout
    parts = out.split()
    return parts[1] if len(parts) > 1 else ""


def keep_rules(client):
    """Effektive keep-Regeln eines Clients (leer = App pruned nicht)."""
    preset = client.get("retention", "client")
    if preset == "custom":
        rules = {k: int(v) for k, v in (client.get("keep") or {}).items() if k in KEEP_KEYS and int(v) > 0}
    else:
        rules = dict(PRESETS.get(preset) or {})
    return rules


def validate(data, existing=None):
    """Eingaben prüfen und einen vollständigen Client-Datensatz zurückgeben."""
    c = dict(DEFAULT_CLIENT)
    if existing:
        c.update(existing)
    c.update({k: v for k, v in data.items() if v is not None})

    name = str(c.get("name", "")).strip()
    if name == "homeassistant":
        raise ValidationError("Der Name „homeassistant“ ist für die Backups von Home Assistant reserviert.")
    if not NAME_RE.match(name):
        raise ValidationError("Name: nur a–z, 0–9, - und _, beginnt mit Buchstabe/Ziffer, max. 32 Zeichen.")
    c["name"] = name

    key = " ".join(str(c.get("public_key", "")).split())
    if not _key_ok(key):
        raise ValidationError("Public-Key ist kein gültiger SSH-Public-Key (eine Zeile, z. B. 'ssh-ed25519 AAAA… kommentar').")
    c["public_key"] = key

    c["append_only"] = bool(c.get("append_only"))
    c["compact"] = bool(c.get("compact", True))
    c["check_data"] = bool(c.get("check_data"))

    if c.get("retention") not in PRESETS:
        raise ValidationError("Unbekannte Aufbewahrung.")
    keep = {}
    for k in KEEP_KEYS:
        v = (c.get("keep") or {}).get(k)
        if v in (None, ""):
            continue
        try:
            v = int(v)
        except (TypeError, ValueError) as e:
            raise ValidationError(f"keep_{k} muss eine Zahl sein.") from e
        if v < 0:
            raise ValidationError(f"keep_{k} darf nicht negativ sein.")
        if v:
            keep[k] = v
    c["keep"] = keep
    within = str(c.get("keep_within") or "").strip()
    if within and not WITHIN_RE.match(within):
        raise ValidationError("„Alles behalten jünger als“: z. B. 7d, 48H, 3m, 1y.")
    c["keep_within"] = within
    if c["retention"] == "custom" and not keep and not within:
        raise ValidationError("Eigene Aufbewahrung braucht mindestens eine Regel (sonst würde alles gelöscht).")

    glob = str(c.get("prune_glob") or "").strip()
    if "\n" in glob or len(glob) > 100:
        raise ValidationError("Archiv-Filter ist ungültig.")
    c["prune_glob"] = glob

    if c.get("check") not in CHECK_VALUES:
        raise ValidationError("Unbekannter Prüftag.")

    try:
        c["overdue_hours"] = int(c.get("overdue_hours") or 0)
    except (TypeError, ValueError) as e:
        raise ValidationError("Überfällig nach: Stunden als Zahl.") from e
    if not 0 <= c["overdue_hours"] <= 24 * 90:
        raise ValidationError("Überfällig nach: 0 bis 2160 Stunden.")

    quota = str(c.get("storage_quota") or "").strip().upper()
    if quota and not QUOTA_RE.match(quota):
        raise ValidationError("Speicherlimit: z. B. 500G oder 2T.")
    c["storage_quota"] = quota

    frm = str(c.get("allowed_from") or "").replace(" ", "")
    if frm and not FROM_RE.match(frm):
        raise ValidationError("Erlaubte Adressen: IPs oder Netze, mit Komma getrennt.")
    c["allowed_from"] = frm

    c["passphrase"] = str(c.get("passphrase") or "")
    c.setdefault("created_at", util.iso(util.now()))
    return c


def public_view(c):
    """Client ohne Geheimnisse, für die Oberfläche."""
    v = {k: val for k, val in c.items() if k != "passphrase"}
    v["has_passphrase"] = bool(c.get("passphrase"))
    v["fingerprint"] = fingerprint(c["public_key"])
    v["keep_effective"] = keep_rules(c)
    return v


class Store:
    def __init__(self):
        self.lock = threading.RLock()

    # Clients -------------------------------------------------------------
    def clients(self):
        with self.lock:
            return util.read_json(CLIENTS_FILE, [])

    def get(self, name):
        return next((c for c in self.clients() if c["name"] == name), None)

    def upsert(self, data, original_name=None):
        with self.lock:
            clients = self.clients()
            existing = next((c for c in clients if c["name"] == (original_name or data.get("name"))), None)
            if original_name and not existing:
                raise ValidationError(f"Client '{original_name}' gibt es nicht.")
            if existing and "passphrase" in data and data["passphrase"] is None:
                data = {k: v for k, v in data.items() if k != "passphrase"}
            c = validate(data, existing)
            if original_name and c["name"] != original_name:
                raise ValidationError("Der Name lässt sich nachträglich nicht ändern (er ist der Repo-Ordner).")
            if not existing and any(x["name"] == c["name"] for x in clients):
                raise ValidationError(f"Client '{c['name']}' gibt es schon.")
            key_body = c["public_key"].split()[1]
            dup = next((x["name"] for x in clients if x["name"] != c["name"]
                        and x["public_key"].split()[1] == key_body), None)
            if dup:
                raise ValidationError(f"Dieser Public-Key gehört schon zu „{dup}“. Jeder Client braucht einen eigenen Schlüssel.")
            clients = [x for x in clients if x["name"] != c["name"]] + [c]
            clients.sort(key=lambda x: x["name"])
            util.write_json(CLIENTS_FILE, clients)
            return c

    def delete(self, name):
        with self.lock:
            clients = self.clients()
            if not any(c["name"] == name for c in clients):
                raise ValidationError(f"Client '{name}' gibt es nicht.")
            util.write_json(CLIENTS_FILE, [c for c in clients if c["name"] != name])

    # Einstellungen -------------------------------------------------------
    def settings(self):
        s = dict(DEFAULT_SETTINGS)
        s.update(util.read_json(SETTINGS_FILE, {}))
        return s

    def set_settings(self, data):
        with self.lock:
            s = self.settings()
            host = str(data.get("client_host", s["client_host"]) or "").strip()
            if host and not re.match(r"^[A-Za-z0-9.:\-\[\]]{1,253}$", host):
                raise ValidationError("Adresse: Hostname oder IP ohne Port.")
            s["client_host"] = host
            util.write_json(SETTINGS_FILE, s)
            return s


def authorized_keys_line(c):
    repo = os.path.join(util.REPO_ROOT, c["name"])
    cmd = f"borg serve --restrict-to-repository {repo}"
    if c.get("append_only"):
        cmd += " --append-only"
    if c.get("storage_quota"):
        cmd += f" --storage-quota {c['storage_quota']}"
    opts = f'restrict,command="{cmd}"'
    if c.get("allowed_from"):
        opts += f',from="{c["allowed_from"]}"'
    return f"{opts} {c['public_key']}"


def write_authorized_keys(clients, mounted):
    """authorized_keys neu schreiben. Ohne eingehängte Platte: leer, damit
    nie in den Container statt auf die Platte geschrieben wird."""
    lines = []
    if mounted:
        for c in clients:
            repo = os.path.join(util.REPO_ROOT, c["name"])
            os.makedirs(repo, exist_ok=True)
            os.chown(repo, *_borg_ids())
            os.chmod(repo, 0o700)
            lines.append(authorized_keys_line(c))
    os.makedirs(os.path.dirname(AUTH_FILE), exist_ok=True)
    tmp = AUTH_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("".join(line + "\n" for line in lines))
    os.chmod(tmp, 0o644)
    os.replace(tmp, AUTH_FILE)


def _borg_ids():
    import pwd

    p = pwd.getpwnam(util.BORG_USER)
    return p.pw_uid, p.pw_gid
