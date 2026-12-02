# SPDX-License-Identifier: GPL-3.0-or-later
"""Home-Assistant-Geräte über MQTT-Discovery.

Ein Gerät „Borg Server“ (Platte, SMART, Wartung, Buttons) und je Client ein
Gerät „Borg <name>“ (letztes Backup, Archive, Größe, Wartung, überfällig).
"""

import json
import threading

import paho.mqtt.client as paho

from . import util

PREFIX = "homeassistant"
BASE = "borg_server"
AVAIL = f"{BASE}/availability"
VERSION = "0"


def _client():
    return paho.Client(paho.CallbackAPIVersion.VERSION2, client_id="borg_server")


class Mqtt:
    def __init__(self, cfg, on_command, version):
        self.cfg = cfg
        self.on_command = on_command
        self.version = version
        self.connected = threading.Event()
        self.published_repos = set()
        self.c = _client()
        if cfg.get("username"):
            self.c.username_pw_set(cfg["username"], cfg.get("password") or None)
        if cfg.get("ssl"):
            self.c.tls_set()
        self.c.will_set(AVAIL, "offline", retain=True)
        self.c.on_connect = self._on_connect
        self.c.on_message = self._on_message
        self.c.on_disconnect = self._on_disconnect
        self.repo_names = []

    def start(self):
        self.c.connect_async(self.cfg["host"], int(self.cfg.get("port", 1883)), keepalive=60)
        self.c.loop_start()

    def stop(self):
        try:
            self.c.publish(AVAIL, "offline", retain=True).wait_for_publish(2)
        except Exception:  # noqa: BLE001 - beim Beenden egal
            pass
        self.c.loop_stop()
        self.c.disconnect()

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            util.log.warning(f"MQTT: Verbindung abgelehnt ({reason_code}).")
            return
        util.log.info("MQTT verbunden, melde Geräte bei Home Assistant an.")
        client.subscribe(f"{BASE}/cmd/#")
        self.publish_discovery(self.repo_names)
        client.publish(AVAIL, "online", retain=True)
        self.connected.set()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self.connected.clear()

    def _on_message(self, client, userdata, msg):
        cmd = msg.topic.split("/", 2)[-1]
        util.log.info(f"MQTT-Befehl: {cmd}")
        try:
            self.on_command(cmd)
        except Exception as e:  # noqa: BLE001 - Fehler nur melden
            util.log.warning(f"MQTT-Befehl {cmd} fehlgeschlagen: {e}")

    # Discovery -----------------------------------------------------------
    def _dev_server(self):
        return {"identifiers": [BASE], "name": "Borg Server", "manufacturer": "ha-borg-server",
                "model": "BorgBackup-Ziel", "sw_version": self.version}

    def _dev_repo(self, name):
        return {"identifiers": [f"{BASE}_{name}"], "name": f"Borg {name}", "manufacturer": "ha-borg-server",
                "model": "Borg-Repo", "via_device": BASE}

    def _cfg(self, component, uid, payload):
        payload.setdefault("availability_topic", AVAIL)
        payload["unique_id"] = uid
        payload["default_entity_id"] = f"{component}.{uid}"
        self.c.publish(f"{PREFIX}/{component}/{uid}/config", json.dumps(payload), retain=True)

    def publish_discovery(self, repo_names):
        dev = self._dev_server()
        st = f"{BASE}/state"
        self._cfg("sensor", "borg_server_free_space", {
            "name": "Freier Platz", "state_topic": st, "value_template": "{{ value_json.free_gib }}",
            "unit_of_measurement": "GiB", "device_class": "data_size", "state_class": "measurement",
            "icon": "mdi:harddisk", "device": dev})
        self._cfg("sensor", "borg_server_used_percent", {
            "name": "Belegt", "state_topic": st, "value_template": "{{ value_json.used_percent }}",
            "unit_of_measurement": "%", "state_class": "measurement", "icon": "mdi:chart-donut", "device": dev})
        self._cfg("sensor", "borg_server_buffer_used", {
            "name": "Puffer belegt", "state_topic": st, "value_template": "{{ value_json.buffer_used_gib }}",
            "unit_of_measurement": "GiB", "device_class": "data_size", "state_class": "measurement",
            "icon": "mdi:tray-full", "device": dev})
        self._cfg("binary_sensor", "borg_server_disk_mounted", {
            "name": "Platte eingehängt", "state_topic": st, "value_template": "{{ 'ON' if value_json.mounted else 'OFF' }}",
            "device_class": "connectivity",
            "entity_category": "diagnostic", "device": dev})
        self._cfg("sensor", "borg_server_smart", {
            "name": "SMART", "state_topic": st, "value_template": "{{ value_json.smart }}",
            "icon": "mdi:harddisk-plus", "entity_category": "diagnostic", "device": dev})
        self._cfg("binary_sensor", "borg_server_disk_problem", {
            "name": "Plattenproblem", "state_topic": st, "value_template": "{{ 'ON' if value_json.disk_problem else 'OFF' }}",
            "device_class": "problem", "device": dev})
        self._cfg("sensor", "borg_server_disk_temperature", {
            "name": "Plattentemperatur", "state_topic": st, "value_template": "{{ value_json.temperature }}",
            "unit_of_measurement": "°C", "device_class": "temperature", "state_class": "measurement",
            "entity_category": "diagnostic", "device": dev})
        self._cfg("sensor", "borg_server_last_maintenance", {
            "name": "Letzte Wartung", "state_topic": st, "value_template": "{{ value_json.last_maintenance }}",
            "device_class": "timestamp", "entity_category": "diagnostic", "device": dev})
        for cmd, label, icon in (("maintenance", "Wartung starten", "mdi:broom"),
                                 ("check", "Prüfung starten", "mdi:shield-check")):
            self._cfg("button", f"borg_server_{cmd}", {
                "name": label, "command_topic": f"{BASE}/cmd/{cmd}", "payload_press": "PRESS",
                "icon": icon, "device": dev})

        for name in repo_names:
            self._publish_repo_discovery(name)
        for gone in self.published_repos - set(repo_names):
            self._remove_repo(gone)
        self.published_repos = set(repo_names)
        self.repo_names = list(repo_names)

    def _publish_repo_discovery(self, name):
        dev = self._dev_repo(name)
        st = f"{BASE}/repo/{name}"
        uid = f"borg_{name.replace('-', '_')}"
        self._cfg("sensor", f"{uid}_last_backup", {
            "name": "Letztes Backup", "state_topic": st, "value_template": "{{ value_json.last_backup }}",
            "device_class": "timestamp", "icon": "mdi:archive-clock", "device": dev})
        self._cfg("sensor", f"{uid}_archives", {
            "name": "Archive", "state_topic": st, "value_template": "{{ value_json.archives }}",
            "state_class": "measurement", "icon": "mdi:archive", "device": dev})
        self._cfg("sensor", f"{uid}_size", {
            "name": "Größe letztes Backup", "state_topic": st, "value_template": "{{ value_json.size_gib }}",
            "unit_of_measurement": "GiB", "device_class": "data_size", "state_class": "measurement", "device": dev})
        self._cfg("sensor", f"{uid}_exclusive", {
            "name": "Exklusiv belegt", "state_topic": st, "value_template": "{{ value_json.exclusive_gib }}",
            "unit_of_measurement": "GiB", "device_class": "data_size", "state_class": "measurement",
            "icon": "mdi:database-lock", "device": dev})
        self._cfg("sensor", f"{uid}_shared", {
            "name": "Gemeinsam genutzt", "state_topic": st, "value_template": "{{ value_json.shared_gib }}",
            "unit_of_measurement": "GiB", "device_class": "data_size", "state_class": "measurement",
            "icon": "mdi:database-sync", "device": dev})
        self._cfg("sensor", f"{uid}_maintenance", {
            "name": "Wartung", "state_topic": st, "value_template": "{{ value_json.maintenance }}",
            "icon": "mdi:broom", "device": dev})
        self._cfg("binary_sensor", f"{uid}_running", {
            "name": "Backup läuft", "state_topic": st, "value_template": "{{ 'ON' if value_json.running else 'OFF' }}",
            "device_class": "running", "icon": "mdi:cloud-upload", "device": dev})
        self._cfg("binary_sensor", f"{uid}_overdue", {
            "name": "Backup überfällig", "state_topic": st, "value_template": "{{ 'ON' if value_json.overdue else 'OFF' }}",
            "device_class": "problem", "device": dev})
        self._cfg("binary_sensor", f"{uid}_error", {
            "name": "Repo-Fehler", "state_topic": st, "value_template": "{{ 'ON' if value_json.error_flag else 'OFF' }}",
            "device_class": "problem",
            "json_attributes_topic": st, "json_attributes_template": "{{ {'fehler': value_json.error} | tojson }}",
            "device": dev})

    def _remove_repo(self, name):
        uid = f"borg_{name.replace('-', '_')}"
        for comp, obj in (("sensor", "last_backup"), ("sensor", "archives"), ("sensor", "size"),
                          ("sensor", "exclusive"), ("sensor", "shared"),
                          ("sensor", "maintenance"), ("binary_sensor", "overdue"), ("binary_sensor", "error"),
                          ("binary_sensor", "running")):
            self.c.publish(f"{PREFIX}/{comp}/{uid}_{obj}/config", "", retain=True)
        self.c.publish(f"{BASE}/repo/{name}", "", retain=True)

    # Zustände ------------------------------------------------------------
    def publish_state(self, server_state, repos):
        if not self.connected.is_set():
            return
        if sorted(repos) != sorted(self.repo_names):
            self.publish_discovery(sorted(repos))
        self.c.publish(f"{BASE}/state", json.dumps(server_state), retain=True)
        for name, r in repos.items():
            m = r.get("maintenance") or {}
            sp = r.get("space")
            self.c.publish(f"{BASE}/repo/{name}", json.dumps({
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
            }), retain=True)
