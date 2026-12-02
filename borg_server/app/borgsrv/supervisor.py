# SPDX-License-Identifier: GPL-3.0-or-later
"""Zugriff auf die Supervisor-API (nur was die App mit Rolle "default" darf)."""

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


def self_info():
    return api("/addons/self/info") or {}


def ssh_port():
    """Host-Port, auf den der SSH-Port der App gelegt ist."""
    net = self_info().get("network") or {}
    return net.get("22/tcp") or int(os.environ.get("SSH_PORT", "2222"))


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
