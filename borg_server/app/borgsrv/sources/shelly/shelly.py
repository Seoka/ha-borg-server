# SPDX-License-Identifier: GPL-3.0-or-later
"""Mit einer Shelly (Gen2 und neuer) im Heimnetz sprechen: RPC über HTTP, ohne Passwort.

Nur lesende Aufrufe, dazu für die Vollsicherung ``Sys.CreateBackup`` und ``Shelly.Reboot``.
Ob eine Shelly gerade etwas schaltet, entscheidet ``busy_reason`` nach den Bedingungen des Clients
(Ausgänge aus, höchstens so viel Watt).
"""

import concurrent.futures
import ipaddress
import json
import re
import unicodedata
import urllib.error
import urllib.request

from ...i18n import tr

TIMEOUT = 10
SCAN_TIMEOUT = 2
SCAN_MAX_ADDRESSES = 256
BUSY_WATTS = 5.0
MOVING_COVER_STATES = ("opening", "closing")
METHOD_MISSING_CODES = (-114, 404)
COMPONENT_NAMES = {"switch": "Ausgang", "cover": "Rollladen", "light": "Licht", "rgb": "Licht", "rgbw": "Licht",
                   "cct": "Licht", "pm1": "Messung", "em1": "Messung"}
SCRIPT_CHUNK = 2048


class ShellyError(Exception):
    """Shelly nicht erreichbar oder Aufruf abgelehnt."""


class Unreachable(ShellyError):
    """Shelly antwortet nicht (aus, nicht im Netz, falsche Adresse); ``detail`` sagt fürs Log, woran es lag."""

    def __init__(self, detail):
        super().__init__(tr("Der Shelly antwortet nicht. Ist er eingeschaltet und im WLAN, stimmt die Adresse?"))
        self.detail = detail


class MethodMissing(ShellyError):
    """Diese Shelly kennt den Aufruf nicht (Gerät oder Firmware ohne die Funktion)."""


def _url(address, path):
    return f"http://{address}/{path.lstrip('/')}"


def _open(request, timeout):
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise Unreachable(str(getattr(e, "reason", e))) from e


def rpc(address, method, params=None, timeout=TIMEOUT):
    """RPC-Aufruf ``method`` an die Shelly unter ``address`` (IP oder IP:Port); liefert ``result``."""
    body = json.dumps({"id": 1, "method": method, "params": params or {}}).encode()
    request = urllib.request.Request(_url(address, "rpc"), data=body, headers={"Content-Type": "application/json"})
    try:
        with _open(request, timeout) as response:
            answer = json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as e:
        answer = _error_body(e)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ShellyError(tr("{method}: keine gültige Antwort", method=method)) from e
    return _result(method, answer)


def _error_body(http_error):
    try:
        return json.loads(http_error.read() or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {"error": {"code": http_error.code, "message": f"HTTP {http_error.code}"}}


def _result(method, answer):
    error = answer.get("error")
    if not error:
        return answer.get("result") or {}
    if error.get("code") in METHOD_MISSING_CODES:
        raise MethodMissing(tr("{method}: nicht vorhanden", method=method))
    raise ShellyError(f"{method}: {error.get('message') or error.get('code')}")


def download_backup(address, timeout=60):
    """Zuletzt gebautes Backup (ZIP) der Shelly, oder None, wenn sie noch keins hat."""
    try:
        with _open(urllib.request.Request(_url(address, "backup.zip")), timeout) as response:
            return response.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise ShellyError(f"backup.zip: HTTP {e.code}") from e



def _script_code(address, script_id):
    code, offset = "", 0
    while True:
        part = rpc(address, "Script.GetCode", {"id": script_id, "offset": offset, "len": SCRIPT_CHUNK})
        chunk = part.get("data") or ""
        code += chunk
        offset += len(chunk.encode())
        if not part.get("left") or not chunk:
            return code


def _kvs(address):
    items, offset = {}, 0
    while True:
        part = rpc(address, "KVS.GetMany", {"offset": offset})
        found = part.get("items") or {}
        if isinstance(found, list):
            items.update({i.get("key"): i for i in found})
        else:
            items.update(found)
        offset += len(found)
        if not found or offset >= (part.get("total") or 0):
            return {"items": items}


def _optional(fn):
    try:
        return fn()
    except MethodMissing:
        return None


def file_name(text):
    """Dateiname aus freiem Text: nur a–z, 0–9, - und _."""
    return re.sub(r"[^a-z0-9_-]+", "-", _ascii(text).lower()).strip("-") or "ohne-name"


def _ascii(text):
    replaced = str(text or "").replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    replaced = replaced.replace("Ä", "Ae").replace("Ö", "Oe").replace("Ü", "Ue")
    return unicodedata.normalize("NFKD", replaced).encode("ascii", "ignore").decode()


def configuration(address):
    """Stufe 1 ohne Neustart: Einstellungen, Skripte, Zeitpläne, Webhooks und KVS als Dateien {Name: Inhalt}."""
    files = {
        "device-info.json": rpc(address, "Shelly.GetDeviceInfo"),
        "config.json": rpc(address, "Shelly.GetConfig"),
    }
    scripts = _optional(lambda: rpc(address, "Script.List"))
    if scripts is not None:
        files["scripts.json"] = scripts
        for script in scripts.get("scripts") or []:
            name = f"scripts/{script['id']}-{file_name(script.get('name'))}.js"
            files[name] = _script_code(address, script["id"])
    for method, name in (("Schedule.List", "schedules.json"), ("Webhook.List", "webhooks.json")):
        result = _optional(lambda m=method: rpc(address, m))
        if result is not None:
            files[name] = result
    kvs = _optional(lambda: _kvs(address))
    if kvs is not None:
        files["kvs.json"] = kvs
    return files


def system_status(address):
    """``Sys.GetStatus``: enthält ``cfg_rev`` und, bei Geräten mit Backup-Funktion, ``backup``."""
    return rpc(address, "Sys.GetStatus")


def supports_backup(sys_status):
    """Kann die Shelly ein volles Backup bauen? (Feld ``backup`` in ``Sys.GetStatus``)"""
    return "backup" in sys_status


def component_name(component):
    """Teil eines Shellys verständlich: „switch:0“ -> „Ausgang 1“, „cover:1“ -> „Rollladen 2“."""
    kind, _, number = component.partition(":")
    label = COMPONENT_NAMES.get(kind, kind)
    return f"{label} {int(number) + 1}" if number.isdigit() else label


def busy_reason(device_status, only_when_off=True, max_watts=BUSY_WATTS):
    """Warum die Shelly jetzt nicht neu starten darf, sonst None.

    ``only_when_off``: nicht, solange ein Ausgang an ist oder ein Rollladen fährt.
    ``max_watts``: nicht, solange an einem Ausgang mehr fließt (None = egal).
    """
    for component, values in sorted(device_status.items()):
        if not isinstance(values, dict):
            continue
        name = component_name(component)
        if only_when_off and values.get("output") is True:
            return tr("{name} ist eingeschaltet", name=name)
        if only_when_off and values.get("state") in MOVING_COVER_STATES:
            return tr("{name} fährt gerade", name=name)
        watts = values.get("apower")
        if max_watts is not None and isinstance(watts, (int, float)) and watts > max_watts:
            return tr("an {name} fließen {watts} W", name=name, watts=f"{watts:.0f}")
    return None


def device_status(address):
    """``Shelly.GetStatus``: Zustand aller Komponenten (Ausgänge, Leistung)."""
    return rpc(address, "Shelly.GetStatus")


def create_backup(address):
    """Verschlüsseltes Backup anfordern; der Shelly baut es erst beim nächsten Start (``reboot``).

    Liefert ``key``: Nur damit lässt sich die ZIP öffnen, der Shelly merkt ihn sich nicht. Bis zum nächsten
    Neustart bietet er die ZIP unter ``/backup.zip`` an.
    """
    return rpc(address, "Sys.CreateBackup", {"encrypt": True})


def reboot(address):
    """Shelly neu starten."""
    return rpc(address, "Shelly.Reboot")


def addresses_in_range(text):
    """„192.168.178.70-89“, „192.168.178.70-192.168.178.89“ oder „192.168.178.64/27“ -> Liste der IPs."""
    text = str(text or "").strip()
    if not text:
        return []
    try:
        if "/" in text:
            network = ipaddress.ip_network(text, strict=False)
            found = list(network.hosts()) or [network.network_address]
        else:
            found = _dash_range(text)
    except ValueError as e:
        raise ValueError(tr("Bereich: z. B. 192.168.178.70-89 oder 192.168.178.64/27.")) from e
    if len(found) > SCAN_MAX_ADDRESSES:
        raise ValueError(tr("Bereich: höchstens {scan_max_addresses} Adressen.", scan_max_addresses=SCAN_MAX_ADDRESSES))
    return [str(a) for a in found]


def _dash_range(text):
    first_text, _, last_text = text.partition("-")
    first = ipaddress.IPv4Address(first_text.strip())
    last_text = last_text.strip() or first_text.strip()
    if "." not in last_text:
        last_text = first_text.strip().rsplit(".", 1)[0] + "." + last_text
    last = ipaddress.IPv4Address(last_text)
    if last < first:
        raise ValueError(tr("Ende vor Anfang"))
    return [ipaddress.IPv4Address(int(first) + i) for i in range(min(int(last) - int(first) + 1,
                                                                    SCAN_MAX_ADDRESSES + 1))]


def _probe(address):
    try:
        info = rpc(address, "Shelly.GetDeviceInfo", timeout=SCAN_TIMEOUT)
    except ShellyError:
        return None
    if not info.get("id"):
        return None
    try:
        supported = supports_backup(rpc(address, "Sys.GetStatus", timeout=SCAN_TIMEOUT))
    except ShellyError:
        supported = None
    return {"address": address, "id": info.get("id"), "name": info.get("name") or "", "model": info.get("model"),
            "app": info.get("app"), "gen": info.get("gen"), "firmware": info.get("ver"),
            "supports_backup": supported, "suggested_name": suggested_client_name(info.get("name"), info.get("id"))}


def scan(addresses):
    """Alle Adressen gleichzeitig fragen; liefert die gefundenen Shellys (in Adress-Reihenfolge)."""
    if not addresses:
        return []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(32, len(addresses))) as pool:
        return [found for found in pool.map(_probe, addresses) if found]


def suggested_client_name(device_name, device_id):
    """Vorschlag für den Client-Namen ``shelly-<name>`` aus dem Namen in der Shelly (sonst ihrer ID)."""
    base = file_name(device_name or device_id).replace("_", "-")
    base = re.sub(r"^shelly-?", "", base) or file_name(device_id)
    return ("shelly-" + base)[:32].rstrip("-")
