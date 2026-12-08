# SPDX-License-Identifier: GPL-3.0-or-later
"""Zugriff auf die Supervisor-API (nur was die App mit Rolle "default" darf)."""

import ipaddress
import json
import os
import urllib.error
import urllib.request

from . import util

BASE = os.environ.get("SUPERVISOR_URL", "http://supervisor")


def _token():
    return os.environ.get("SUPERVISOR_TOKEN")


def api(path, method="GET", body=None, timeout=10):
    if not _token():
        return None
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Authorization", f"Bearer {_token()}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r).get("data")
    except (urllib.error.URLError, OSError, ValueError) as e:
        util.log.info(f"Supervisor-API {path}: {e}")
        return None


def fire_event(event_type, data):
    """Ereignis in Home Assistant auslösen (braucht ``homeassistant_api``); True, wenn HA es angenommen hat."""
    if not _token():
        return False
    req = urllib.request.Request(f"{BASE}/core/api/events/{event_type}", data=json.dumps(data).encode(),
                                 method="POST")
    req.add_header("Authorization", f"Bearer {_token()}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10):
            return True
    except (urllib.error.URLError, OSError) as e:
        util.log.info(f"Ereignis {event_type} an Home Assistant: {e}")
        return False


def self_info():
    return api("/addons/self/info") or {}


def ssh_port():
    """Host-Port, auf den der SSH-Port der App gelegt ist."""
    net = self_info().get("network") or {}
    return net.get("22/tcp") or int(os.environ.get("SSH_PORT", "2222"))


def lan_port(container_port):
    """Host-Port, auf den ein Container-Port gelegt ist (None = nicht freigegeben); im Test per Umgebung."""
    port = (self_info().get("network") or {}).get(f"{container_port}/tcp")
    from_env = os.environ.get(f"LAN_PORT_{container_port}")
    return port or (int(from_env) if from_env else None)


def set_lan_port(container_port, host_port):
    """Host-Port eines Container-Ports in der App-Konfiguration setzen (wirkt nach einem Neustart der App)."""
    network = dict(self_info().get("network") or {})
    network[f"{container_port}/tcp"] = host_port
    return api("/addons/self/options", method="POST", body={"network": network}) is not None


def stored_options():
    """App-Optionen, wie der Supervisor sie gespeichert hat (samt Einträgen, die das Schema nicht mehr kennt)."""
    return self_info().get("options") or {}


def replace_options(options):
    """Gespeicherte App-Optionen vollständig ersetzen; was fehlt, ist danach weg (wirkt ohne Neustart)."""
    return api("/addons/self/options", method="POST", body={"options": options}) is not None


def restart_self():
    """App über den Supervisor neu starten."""
    return api("/addons/self/restart", method="POST", timeout=30) is not None


def host_addresses():
    """IPv4-Adressen des HA-Hosts (für den Kopierblock der Clients)."""
    info = api("/network/info") or {}
    out = []
    for iface in info.get("interfaces", []):
        for addr in (iface.get("ipv4") or {}).get("address", []) or []:
            ip = addr.split("/")[0]
            if iface.get("primary"):
                out.insert(0, ip)
            else:
                out.append(ip)
    return out


def mqtt():
    """MQTT-Zugang vom Supervisor (services: mqtt:want). Im Test per Umgebung."""
    if os.environ.get("MQTT_HOST"):
        return {"host": os.environ["MQTT_HOST"], "port": int(os.environ.get("MQTT_PORT", "1883")),
                "username": os.environ.get("MQTT_USER", ""), "password": os.environ.get("MQTT_PASSWORD", ""),
                "ssl": False}
    return api("/services/mqtt")


def home_network():
    """Heimnetz des HA-Hosts (Haupt-Schnittstelle, höchstens /24 um seine IP), z. B. „192.168.178.0/24“, oder None."""
    interfaces = (api("/network/info") or {}).get("interfaces") or []
    for interface in sorted(interfaces, key=lambda i: not i.get("primary")):
        for address in (interface.get("ipv4") or {}).get("address") or []:
            network = _sensible_network(address)
            if network:
                return network
    return os.environ.get("HOME_NETWORK") or None


def _sensible_network(address):
    try:
        own = ipaddress.ip_interface(address)
    except ValueError:
        return None
    if own.version != 4 or not own.is_private or own.is_loopback:
        return None
    prefix = max(own.network.prefixlen, 24)
    return str(ipaddress.ip_interface(f"{own.ip}/{prefix}").network)
