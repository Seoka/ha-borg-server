# SPDX-License-Identifier: GPL-3.0-or-later
"""Home-Assistant-Geräte über MQTT-Discovery, an einen oder mehrere Broker.

Ein Gerät „Borg Server“ (Platte, SMART, Wartung, Buttons) und je Client ein
Gerät „Borg <name>“ (letztes Backup, Archive, Größe, Wartung, überfällig).
Je Broker gehen nur die gewählten Datengruppen raus; abgewählte Entitäten
werden beim Verbinden auf dem Broker wieder entfernt.
"""

import json
import threading

import paho.mqtt.client as paho

from . import util
from .i18n import tr, tr_later

PREFIX = "homeassistant"
BASE = "borg_server"
AVAIL = f"{BASE}/availability"
STATE = f"{BASE}/state"
VERSION = "0"
SERVER_GROUPS = ("disk", "smart", "maintenance")
ALL_GROUPS = SERVER_GROUPS + ("clients",)
GROUP_FIELDS = {
    "smart": ("smart", "smart_detail", "temperature"),
    "maintenance": ("last_maintenance", "maintenance_state", "maintenance_repo"),
}
REPO_ENTITIES = (("sensor", "last_backup"), ("sensor", "archives"), ("sensor", "size"), ("sensor", "exclusive"),
                 ("sensor", "shared"), ("sensor", "maintenance"), ("binary_sensor", "overdue"),
                 ("binary_sensor", "error"), ("binary_sensor", "running"))
COMMANDS = (("maintenance", tr_later("Wartung starten"), "mdi:broom"), ("check", tr_later("Prüfung starten"), "mdi:shield-check"))


def _client(client_id="borg_server"):
    return paho.Client(paho.CallbackAPIVersion.VERSION2, client_id=client_id)


def server_fields(server_state, groups):
    """Felder des Server-Zustands, die zu den gewählten Datengruppen gehören."""
    hidden = {f for g, fields in GROUP_FIELDS.items() if g not in groups for f in fields}
    if "disk" not in groups:
        shown = {f for g, fields in GROUP_FIELDS.items() if g in groups for f in fields}
        return {k: v for k, v in server_state.items() if k in shown}
    return {k: v for k, v in server_state.items() if k not in hidden}


def repo_payload(r):
    """Zustand eines Clients, wie ihn die Entitäten seines Geräts lesen."""
    m = r.get("maintenance") or {}
    sp = r.get("space")
    return {
        "last_backup": r.get("last_backup"),
        "archives": r.get("archives", 0),
        "size_gib": round((r.get("size") or 0) / 2**30, 2),
        "exclusive_gib": round(sp["exclusive"] / 2**30, 2) if sp else None,
        "shared_gib": round(sp["shared"] / 2**30, 2) if sp else None,
        "maintenance": m.get("state", "unbekannt"),
        "overdue": bool(r.get("overdue")),
        "running": (r.get("active") or {}).get("state") == "sichert",
        "error_flag": r.get("state") == "fehler" or m.get("state") == "fehler",
        "error": r.get("error") or m.get("message") or "",
    }


def _uid(name):
    return f"borg_{name.replace('-', '_')}"


class Mqtt:
    """Verbindung zu einem Broker samt Discovery und Zuständen der gewählten Daten."""

    def __init__(self, cfg, on_command, version, selection=None, client_id="borg_server", label=""):
        self.cfg = cfg
        self.on_command = on_command
        self.version = version
        self.selection = selection or {"data": list(ALL_GROUPS), "clients": None}
        self.label = label or cfg.get("host", "")
        self.connected = threading.Event()
        self.published_repos = set()
        self.c = _client(client_id)
        if cfg.get("username"):
            self.c.username_pw_set(cfg["username"], cfg.get("password") or None)
        if cfg.get("ssl"):
            self.c.tls_set()
        self.c.will_set(AVAIL, "offline", retain=True)
        self.c.on_connect = self._on_connect
        self.c.on_message = self._on_message
        self.c.on_disconnect = self._on_disconnect
        self.repo_names = []

    def has(self, group):
        """Geht diese Datengruppe an den Broker?"""
        return group in self.selection["data"]

    def selected_repos(self, names):
        """Die Clients aus ``names``, die an diesen Broker gehen."""
        if not self.has("clients"):
            return []
        wanted = self.selection.get("clients")
        return [n for n in names if wanted is None or n in wanted]

    def start(self):
        """Verbindung im Hintergrund aufbauen (verbindet sich bei Abbrüchen neu)."""
        self.c.connect_async(self.cfg["host"], int(self.cfg.get("port", 1883)), keepalive=60)
        self.c.loop_start()

    def stop(self):
        """Offline melden und Verbindung beenden."""
        try:
            self.c.publish(AVAIL, "offline", retain=True).wait_for_publish(2)
        except Exception:
            pass
        self.c.loop_stop()
        self.c.disconnect()

    def retire(self):
        """Alle Entitäten vom Broker entfernen (Broker entfernt oder abgeschaltet), dann beenden."""
        if self.connected.is_set():
            try:
                self._clear_server_groups(ALL_GROUPS)
                for name in set(self.repo_names) | self.published_repos:
                    self._remove_repo(name)
                self.c.publish(STATE, "", retain=True)
            except Exception as e:
                util.log.info(f"MQTT {self.label}: Entitäten nicht entfernt ({e}).")
        self.stop()

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            util.log.warning(f"MQTT {self.label}: Verbindung abgelehnt ({reason_code}).")
            return
        util.log.info(f"MQTT {self.label} verbunden, melde Geräte bei Home Assistant an.")
        if self.has("maintenance"):
            client.subscribe(f"{BASE}/cmd/#")
        self.publish_discovery(self.repo_names)
        client.publish(AVAIL, "online", retain=True)
        self.connected.set()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self.connected.clear()

    def _on_message(self, client, userdata, msg):
        cmd = msg.topic.split("/", 2)[-1]
        util.log.info(f"MQTT-Befehl über {self.label}: {cmd}")
        try:
            self.on_command(cmd)
        except Exception as e:
            util.log.warning(f"MQTT-Befehl {cmd} fehlgeschlagen: {e}")

    def _dev_server(self):
        return {"identifiers": [BASE], "name": "Borg Server", "manufacturer": "ha-borg-server",
                "model": "BorgBackup-Ziel", "sw_version": self.version}

    def _dev_repo(self, name):
        dev = {"identifiers": [f"{BASE}_{name}"], "name": f"Borg {name}", "manufacturer": "ha-borg-server",
               "model": "Borg-Repo"}
        if any(self.has(g) for g in SERVER_GROUPS):
            dev["via_device"] = BASE
        return dev

    def _cfg(self, component, uid, payload):
        payload.setdefault("availability_topic", AVAIL)
        payload["unique_id"] = uid
        payload["default_entity_id"] = f"{component}.{uid}"
        self.c.publish(f"{PREFIX}/{component}/{uid}/config", json.dumps(payload), retain=True)

    def _clear(self, component, uid):
        self.c.publish(f"{PREFIX}/{component}/{uid}/config", "", retain=True)

    def publish_discovery(self, repo_names):
        """Gewählte Entitäten anmelden, abgewählte und verschwundene Clients entfernen."""
        for group, publish in (("disk", self._publish_disk), ("smart", self._publish_smart),
                               ("maintenance", self._publish_maintenance)):
            if self.has(group):
                publish(self._dev_server())
            else:
                self._clear_server_groups((group,))
        if not any(self.has(g) for g in SERVER_GROUPS):
            self.c.publish(STATE, "", retain=True)
        selected = self.selected_repos(repo_names)
        for name in selected:
            self._publish_repo_discovery(name)
        for gone in (self.published_repos | set(repo_names)) - set(selected):
            self._remove_repo(gone)
        self.published_repos = set(selected)
        self.repo_names = list(repo_names)

    def _server_entities(self):
        return {
            "disk": (("sensor", "borg_server_free_space"), ("sensor", "borg_server_used_percent"),
                     ("sensor", "borg_server_buffer_used"), ("binary_sensor", "borg_server_disk_mounted"),
                     ("binary_sensor", "borg_server_disk_problem")),
            "smart": (("sensor", "borg_server_smart"), ("sensor", "borg_server_disk_temperature")),
            "maintenance": (("sensor", "borg_server_last_maintenance"),
                            *(("button", f"borg_server_{cmd}") for cmd, _, _ in COMMANDS)),
        }

    def _clear_server_groups(self, groups):
        entities = self._server_entities()
        for group in groups:
            for component, uid in entities.get(group, ()):
                self._clear(component, uid)

    def _publish_disk(self, dev):
        self._cfg("sensor", "borg_server_free_space", {
            "name": tr("Freier Platz"), "state_topic": STATE, "value_template": "{{ value_json.free_gib }}",
            "unit_of_measurement": "GiB", "device_class": "data_size", "state_class": "measurement",
            "icon": "mdi:harddisk", "device": dev})
        self._cfg("sensor", "borg_server_used_percent", {
            "name": tr("Belegt"), "state_topic": STATE, "value_template": "{{ value_json.used_percent }}",
            "unit_of_measurement": "%", "state_class": "measurement", "icon": "mdi:chart-donut", "device": dev})
        self._cfg("sensor", "borg_server_buffer_used", {
            "name": tr("Puffer belegt"), "state_topic": STATE, "value_template": "{{ value_json.buffer_used_gib }}",
            "unit_of_measurement": "GiB", "device_class": "data_size", "state_class": "measurement",
            "icon": "mdi:tray-full", "device": dev})
        self._cfg("binary_sensor", "borg_server_disk_mounted", {
            "name": tr("Platte eingehängt"), "state_topic": STATE,
            "value_template": "{{ 'ON' if value_json.mounted else 'OFF' }}", "device_class": "connectivity",
            "entity_category": "diagnostic", "device": dev})
        self._cfg("binary_sensor", "borg_server_disk_problem", {
            "name": tr("Plattenproblem"), "state_topic": STATE,
            "value_template": "{{ 'ON' if value_json.disk_problem else 'OFF' }}", "device_class": "problem",
            "device": dev})

    def _publish_smart(self, dev):
        self._cfg("sensor", "borg_server_smart", {
            "name": tr("SMART"), "state_topic": STATE, "value_template": "{{ value_json.smart }}",
            "icon": "mdi:harddisk-plus", "entity_category": "diagnostic", "device": dev})
        self._cfg("sensor", "borg_server_disk_temperature", {
            "name": tr("Plattentemperatur"), "state_topic": STATE, "value_template": "{{ value_json.temperature }}",
            "unit_of_measurement": "°C", "device_class": "temperature", "state_class": "measurement",
            "entity_category": "diagnostic", "device": dev})

    def _publish_maintenance(self, dev):
        self._cfg("sensor", "borg_server_last_maintenance", {
            "name": tr("Letzte Wartung"), "state_topic": STATE, "value_template": "{{ value_json.last_maintenance }}",
            "device_class": "timestamp", "entity_category": "diagnostic", "device": dev})
        for cmd, label, icon in COMMANDS:
            self._cfg("button", f"borg_server_{cmd}", {
                "name": tr(label), "command_topic": f"{BASE}/cmd/{cmd}", "payload_press": "PRESS",
                "icon": icon, "device": dev})

    def _publish_repo_discovery(self, name):
        dev = self._dev_repo(name)
        st = f"{BASE}/repo/{name}"
        uid = _uid(name)
        self._cfg("sensor", f"{uid}_last_backup", {
            "name": tr("Letztes Backup"), "state_topic": st, "value_template": "{{ value_json.last_backup }}",
            "device_class": "timestamp", "icon": "mdi:archive-clock", "device": dev})
        self._cfg("sensor", f"{uid}_archives", {
            "name": tr("Archive"), "state_topic": st, "value_template": "{{ value_json.archives }}",
            "state_class": "measurement", "icon": "mdi:archive", "device": dev})
        self._cfg("sensor", f"{uid}_size", {
            "name": tr("Größe letztes Backup"), "state_topic": st, "value_template": "{{ value_json.size_gib }}",
            "unit_of_measurement": "GiB", "device_class": "data_size", "state_class": "measurement", "device": dev})
        self._cfg("sensor", f"{uid}_exclusive", {
            "name": tr("Exklusiv belegt"), "state_topic": st, "value_template": "{{ value_json.exclusive_gib }}",
            "unit_of_measurement": "GiB", "device_class": "data_size", "state_class": "measurement",
            "icon": "mdi:database-lock", "device": dev})
        self._cfg("sensor", f"{uid}_shared", {
            "name": tr("Gemeinsam genutzt"), "state_topic": st, "value_template": "{{ value_json.shared_gib }}",
            "unit_of_measurement": "GiB", "device_class": "data_size", "state_class": "measurement",
            "icon": "mdi:database-sync", "device": dev})
        self._cfg("sensor", f"{uid}_maintenance", {
            "name": tr("Wartung"), "state_topic": st, "value_template": "{{ value_json.maintenance }}",
            "icon": "mdi:broom", "device": dev})
        self._cfg("binary_sensor", f"{uid}_running", {
            "name": tr("Backup läuft"), "state_topic": st, "value_template": "{{ 'ON' if value_json.running else 'OFF' }}",
            "device_class": "running", "icon": "mdi:cloud-upload", "device": dev})
        self._cfg("binary_sensor", f"{uid}_overdue", {
            "name": tr("Backup überfällig"), "state_topic": st, "value_template": "{{ 'ON' if value_json.overdue else 'OFF' }}",
            "device_class": "problem", "device": dev})
        self._cfg("binary_sensor", f"{uid}_error", {
            "name": tr("Repo-Fehler"), "state_topic": st, "value_template": "{{ 'ON' if value_json.error_flag else 'OFF' }}",
            "device_class": "problem",
            "json_attributes_topic": st, "json_attributes_template": "{{ {'fehler': value_json.error} | tojson }}",
            "device": dev})

    def _remove_repo(self, name):
        uid = _uid(name)
        for component, obj in REPO_ENTITIES:
            self._clear(component, f"{uid}_{obj}")
        self.c.publish(f"{BASE}/repo/{name}", "", retain=True)

    def publish_state(self, server_state, repos):
        """Zustände der gewählten Daten senden (nur, solange verbunden)."""
        if not self.connected.is_set():
            return
        if sorted(repos) != sorted(self.repo_names):
            self.publish_discovery(sorted(repos))
        if any(self.has(g) for g in SERVER_GROUPS):
            self.c.publish(STATE, json.dumps(server_fields(server_state, self.selection["data"])), retain=True)
        for name in self.selected_repos(list(repos)):
            self.c.publish(f"{BASE}/repo/{name}", json.dumps(repo_payload(repos[name])), retain=True)


class Hub:
    """Alle konfigurierten Broker: startet, ändert und entfernt Verbindungen je Broker."""

    def __init__(self, on_command, version):
        self.on_command = on_command
        self.version = version
        self.links = {}
        self.wanted = {}

    def apply(self, brokers, repo_names):
        """Verbindungen an ``brokers`` (ID -> {name, connection, selection}) angleichen.

        Unveränderte Broker bleiben verbunden, geänderte verbinden sich neu,
        entfernte oder abgeschaltete räumen ihre Entitäten weg.
        """
        for broker_id in [i for i in self.links if i not in brokers]:
            self._retire(broker_id)
        for broker_id, broker in brokers.items():
            if self.wanted.get(broker_id) == broker:
                continue
            if broker_id in self.links:
                self._stop(broker_id)
            self._start(broker_id, broker, repo_names)

    def _start(self, broker_id, broker, repo_names):
        link = Mqtt(broker["connection"], self.on_command, self.version, broker["selection"],
                    client_id=f"{BASE}-{broker_id}", label=broker["name"])
        link.repo_names = list(repo_names)
        link.start()
        self.links[broker_id] = link
        self.wanted[broker_id] = broker

    def _stop(self, broker_id):
        link = self.links.pop(broker_id)
        self.wanted.pop(broker_id, None)
        try:
            link.stop()
        except Exception as e:
            util.log.info(f"MQTT {link.label} beenden: {e}")

    def _retire(self, broker_id):
        link = self.links.pop(broker_id)
        self.wanted.pop(broker_id, None)
        util.log.info(f"MQTT {link.label}: entfernt oder abgeschaltet, räume Entitäten weg.")
        try:
            link.retire()
        except Exception as e:
            util.log.info(f"MQTT {link.label} beenden: {e}")

    def publish_state(self, server_state, repos):
        """Zustand an alle Broker senden; ein gestörter Broker hält die anderen nicht auf."""
        for link in list(self.links.values()):
            try:
                link.publish_state(server_state, repos)
            except Exception as e:
                util.log.warning(f"MQTT {link.label}: {e}")

    def status(self):
        """Je Broker-ID: verbunden oder nicht (für die Oberfläche)."""
        return {broker_id: link.connected.is_set() for broker_id, link in self.links.items()}

    def stop(self):
        """Alle Verbindungen beenden (App stoppt), Entitäten bleiben."""
        for broker_id in list(self.links):
            self._stop(broker_id)
