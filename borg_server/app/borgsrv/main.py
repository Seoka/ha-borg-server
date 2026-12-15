# SPDX-License-Identifier: GPL-3.0-or-later
"""Einstiegspunkt: Platte einhängen, sshd, Zeitpläne, MQTT und Oberfläche."""

import datetime as dt
import os
import signal
import threading
import time
from contextlib import contextmanager

from . import (
    archivestatus,
    disks,
    downloads,
    fritzmail,
    haagent,
    haapi,
    identity,
    inbox,
    jobs,
    legacyoptions,
    maintenance,
    mqtt,
    mqttbrokers,
    naming,
    repo,
    shellybackup,
    smart,
    sshd,
    store,
    supervisor,
    transfer,
    usage,
    util,
    vault,
    web,
)

VERSION = os.environ.get("APP_VERSION", "dev")
STATUS_INTERVAL = int(os.environ.get("STATUS_INTERVAL", "600"))
SMART_INTERVAL = int(os.environ.get("SMART_INTERVAL", "1800"))


def borg_version():
    """Ausgabe von ``borg --version``."""
    r = util.run(["borg", "--version"])
    return r.stdout.strip() or "borg nicht gefunden"


class App:
    """Die App: Platte, sshd, Repo, Jobs, Zeitplan, MQTT und Oberfläche."""

    def __init__(self):
        self.opts = util.options()
        self.disk_value = self.opts.get("disk") or ""
        self.store = store.Store()
        self.archive_status = archivestatus.ArchiveStatus(self.store, self._ha_status_per_client,
                                                          lambda: {**self.shellys.errors(), **self.fritzbox.errors()})
        self.sshd = sshd.Sshd()
        self.mqtt = mqtt.Hub(self.on_command, VERSION)
        self.disk_error = None
        self.disk_lock = threading.Lock()
        self.maint_lock = threading.Lock()
        self.repo_error = None
        self.jobs = jobs.Jobs(on_change=self.publish)
        self.stopping = threading.Event()
        self.started = threading.Event()
        self.wake = threading.Event()
        self.smart = {"state": "unbekannt"}
        self.ha_status = {}
        self.inbox = inbox.Inbox(self.store, self.template, self.client_names, self.refresh_status, self.repo_turn,
                                 self.disk_lock)
        self.shellys = shellybackup.Shellys(self.store, self.template, self.client_names, self.refresh_status,
                                            self.repo_turn, self.disk_lock)
        self.fritzbox = fritzmail.Mailbox(self.store, self.template, self.client_names, self.refresh_status,
                                          self.repo_turn, self.disk_lock)

    def _ha_status_per_client(self):
        return {**(self.ha_status or {}), "receiving": haagent.receiving()}

    def mount(self):
        """Ausgewählte Platte einhängen; Fehler stehen danach in ``disk_error``."""
        if not self.disk_value:
            self.disk_error = "Keine Platte ausgewählt (App-Konfiguration)."
            util.log.warning(self.disk_error)
            return False
        try:
            disks.mount(self.disk_value)
            disks.spindown(self.opts.get("hdd_idle_minutes") or 0, self.disk_value)
            self.disk_error = None
            return True
        except disks.DiskError as e:
            self.disk_error = str(e)
            if "nicht gefunden" in self.disk_error:
                self.disk_error += (" Neuer Host oder anderer Anschluss: Platte in der App-Konfiguration "
                                    "auswählen und die App neu starten.")
            util.log.warning(f"Platte nicht eingehängt: {e}")
            return False

    def sync_identity(self):
        """Identität (Host-Keys, Clients, Einstellungen, Token) mit der Platte abgleichen."""
        try:
            return identity.sync()
        except OSError as e:
            util.log.warning(f"Identität auf der Platte: {e}")
            return None

    def resolve_identity(self, keep):
        """Konflikt auflösen: keep = "disk" (von der Platte übernehmen) oder "data" (Platte überschreiben)."""
        if not util.is_mounted() or not identity.has_disk_copy():
            raise RuntimeError("Keine Identität auf der Platte.")
        if keep == "disk":
            identity.restore()
            util.log.info("Identität von der Platte übernommen (aus der Oberfläche).")
            if vault.reload() == vault.OPEN:
                self._use_new_secrets()
        elif keep == "data":
            identity.save(force=True)
            util.log.info("Identität dieser Installation auf die Platte geschrieben (aus der Oberfläche).")
        else:
            raise ValueError("keep: disk oder data")
        self.refresh_status()

    def _use_new_secrets(self):
        self.store.move_secrets_to_vault()
        sshd.ensure_host_keys()
        haapi.token()
        self.sshd.stop()
        self.apply_clients()
        self.inbox.stop()
        self.inbox.wake.set()
        haapi.announce()
        self.apply_mqtt()

    def unlock_vault(self, text):
        """Hauptschlüssel aus der Oberfläche: Tresor öffnen; läuft die App schon, Dienste mit den Geheimnissen neu."""
        vault.unlock(text)
        if self.started.is_set():
            self._use_new_secrets()
        self.refresh_status()

    def start_vault_over(self):
        """Ohne Hauptschlüssel neu anfangen: leerer Tresor, neue Host-Keys, neues Token, neue Geräte-ID."""
        vault.start_over()
        if self.started.is_set():
            self._use_new_secrets()
        self.refresh_status()

    def template(self):
        """Aktuelles Namensschema der Archive."""
        return self.store.settings()["archive_template"]

    def client_names(self):
        """Alle Clientnamen samt Home Assistant."""
        return self.store.client_names()

    def prepare_repo(self):
        """Gemeinsames Repo anlegen bzw. alte Repos übernehmen (vor sshd)."""
        self.repo_error = None
        if not util.is_mounted():
            return
        try:
            with repo.write_lock:
                repo.ensure(self.template(), self.client_names())
                if not self.sshd.running and not self._borg_running():
                    holders = repo.clear_stale_locks()
                    if holders:
                        util.log.warning(f"Repo: verwaiste Sperre eines abgebrochenen Laufs aufgehoben ({', '.join(holders)}).")
            transfer.configure(lambda: self.store.settings()["buffer_gib"], self.apply_clients)
            transfer.prepare()
        except Exception as e:
            self.repo_error = str(e)
            util.log.warning(f"Repo: {e}")

    def apply_clients(self):
        """authorized_keys schreiben; sshd nur mit eingehängter Platte und Repo."""
        buf = transfer.config() if util.is_mounted() and transfer.get().ready() else None
        repo.write_serve_config(self.template(), self.client_names(), buf)
        mounted = util.is_mounted() and repo.exists()
        store.write_authorized_keys(self.store.clients(), mounted)
        if mounted and not self.sshd.running:
            self.sshd.start()
        elif not mounted:
            self.sshd.stop()

    @staticmethod
    def _borg_running():
        return any(util.run(["pgrep", *a]).returncode == 0 for a in (["-x", "borg"], ["-f", "borgsrv.serve"]))

    def _stop_borg(self):
        util.run(["pkill", "-TERM", "-x", "borg"])
        for _ in range(60):
            if util.run(["pgrep", "-x", "borg"]).returncode != 0:
                return
            time.sleep(1)
        util.run(["pkill", "-KILL", "-x", "borg"])

    def format(self, unchecked, filesystem, label):
        """Platte formatieren: sshd und borg stoppen, aushängen, formatieren, alles wieder hochfahren."""
        with self.disk_lock:
            util.log.info("Formatieren angefordert, stoppe sshd und hänge die Platte aus.")
            self.sshd.stop()
            self.inbox.stop()
            store.write_authorized_keys([], False)
            self._stop_borg()
            usage.tracker.close(pause=True)
            if util.is_mounted():
                disks.umount()
            try:
                disks.format_disk(self.disk_value, unchecked, filesystem, label)
            finally:
                usage.tracker.resume()
                self.mount()
                self.sync_identity()
                self.prepare_repo()
                self.apply_clients()
            self.archive_status.refresh(force=True)

    @contextmanager
    def repo_turn(self):
        """Das Repo für die App: warten (sichtbar am Job), bis Übertragung, Wartung oder ein direkt
        schreibender Client fertig ist."""
        self.jobs.report_waiting("wartet auf Repo")
        with repo.write_lock:
            while repo.direct_writer_active():
                time.sleep(5)
            self.jobs.report_waiting(None)
            yield

    def maintenance(self, names=None, only_check=False, force_check=False):
        """prune je Client nach seinen Regeln, danach compact und (am Prüftag) check des Repos."""
        with self.maint_lock:
            self._require_repo()
            self.jobs.report_waiting("wartet auf Übertragung aus dem Puffer")
            transfer.drain(self.publish, timeout=600)
            settings = self.store.settings()
            clients = [c for c in self.store.clients() if names is None or c["name"] in names]
            results, problems, steps = [], [], []
            with self.repo_turn():
                if not only_check:
                    results = self._prune_clients(clients, settings)
                    self._compact_into(steps, problems)
                if only_check or force_check or self._is_check_day(settings):
                    self._check_into(steps, problems, settings)
            repo.invalidate()
            return self._finish_maintenance(results, problems, steps)

    @staticmethod
    def _require_repo():
        if not repo.available():
            raise RuntimeError("Platte oder Repo fehlt.")

    def _prune_clients(self, clients, settings):
        archives = repo.archives(force=True, template=settings["archive_template"], clients=self.client_names())
        return [maintenance.prune(c, archives) for c in clients]

    @staticmethod
    def _compact_into(steps, problems):
        error = maintenance.compact()
        if error == maintenance.DEFERRED:
            steps.append("compact verschoben")
        elif error:
            problems.append(error)
        else:
            steps.append("compact")

    @staticmethod
    def _is_check_day(settings):
        today = util.now().strftime("%a").lower()[:3]
        return settings["check"] in ("daily", today)

    @staticmethod
    def _check_into(steps, problems, settings):
        error = maintenance.check(settings["check_data"])
        if error:
            problems.append(error)
        else:
            steps.append("check")

    def _finish_maintenance(self, results, problems, steps):
        repo_result = {"state": "fehler" if problems else "ok", "message": "; ".join(problems),
                       "steps": steps, "at": util.iso(util.now())}
        data = maintenance.save_maintenance(results, repo_result)
        self.archive_status.refresh(force=True)
        failed = [r["name"] for r in results if r["state"] == "fehler"] + (["Repo"] if problems else [])
        util.log.info(f"Wartung beendet: {data['state']}")
        return f"Fehler bei: {', '.join(failed)}" if failed else "ok"

    def resume_rename(self):
        """Archive, die nicht zum aktuellen Schema passen (Umbenennen abgebrochen), nach früheren Schemata umbenennen."""
        if not repo.available():
            return
        current = self.template()
        try:
            items = repo.archives(force=True, template=current, clients=self.client_names())
        except repo.RepoError as e:
            util.log.warning(f"Schema prüfen: {e}")
            return
        stray = [a["name"] for a in items if not a.get("client")]
        if not stray:
            return
        templates = self._earlier_templates_matching(stray, current)
        if not templates:
            util.log.warning(f"{len(stray)} Archiv(e) passen zu keinem bekannten Schema, Namen bleiben.")
            return
        util.log.info(f"{len(stray)} Archiv(e) haben noch ein früheres Schema; Umbenennen wird fortgesetzt.")

        def run():
            return "; ".join(self.rename_archives(t) for t in templates)
        self.jobs.start("rename", "Archive umbenennen (fortgesetzt)", run)

    def _earlier_templates_matching(self, names, current):
        history = self.store.settings().get("template_history", [])
        candidates = [t for t in dict.fromkeys(history + [naming.DEFAULT_TEMPLATE, naming.OLD_DEFAULT]) if t != current]
        matching = []
        for template in candidates:
            try:
                if any(naming.owner(template, n, self.client_names()) for n in names):
                    matching.append(template)
            except naming.TemplateError:
                continue
        return matching

    def rename_archives(self, old_template):
        """Alle Archive vom alten aufs aktuelle Schema umbenennen (Puffer vorher leeren)."""
        self.jobs.report_waiting("wartet auf Übertragung aus dem Puffer")
        if not transfer.drain(self.publish):
            util.log.warning("Umbenennen: es sind noch Stände im Puffer (Sitzungen laufen); diese behalten ihren Namen.")
        with self.repo_turn():
            n = repo.rename_all(self.template(), old_template=old_template, clients=self.client_names())
        self.refresh_status(force=True)
        return f"{n} Archiv(e) umbenannt"

    def delete_archives(self, names, compact=False):
        """Gewählte Archive löschen (aus der Oberfläche), auf Wunsch gleich compact."""
        with self.maint_lock:
            self._require_repo()
            with self.repo_turn():
                existing = {a["name"] for a in repo.archives(force=True, template=self.template(),
                                                             clients=self.client_names())}
                deleted = [n for n in names if n in existing]
                util.log.info(f"Löschen aus der Oberfläche: {len(deleted)} Archiv(e)")
                failed = repo.delete_archives(deleted)
                if failed:
                    repo.invalidate()
                    raise RuntimeError(f"Löschen: {repo.short_error(failed)}")
                message = f"{len(deleted)} gelöscht" + self._space_after_delete(deleted, compact)
            repo.invalidate()
            self.refresh_status(force=True)
            return message

    @staticmethod
    def _space_after_delete(deleted, compact):
        if not deleted:
            return ""
        if not compact:
            return ", Platz wird bei der nächsten Wartung freigegeben"
        error = maintenance.compact()
        if error == maintenance.DEFERRED:
            return ", Platz wird bei der nächsten Wartung freigegeben (gerade laufen Sicherungen)"
        if error:
            return f"; {error}"
        return ", Platz freigegeben"

    def on_command(self, cmd):
        """Befehl aus MQTT (Buttons in Home Assistant): Wartung oder Prüfung starten."""
        if cmd == "maintenance":
            self.jobs.start("maintenance", "Wartung", lambda: self.maintenance())
        elif cmd == "check":
            self.jobs.start("maintenance", "Prüfung", lambda: self.maintenance(only_check=True))

    def server_state(self):
        """Zustand des Servers (Platte, SMART, Wartung, Repo, Puffer, Belegung) für Oberfläche und MQTT."""
        disk = util.disk_usage() if util.is_mounted() else None
        m = util.read_json(maintenance.MAINT_FILE, {})
        sm = self.smart
        buf = self._buffer_state()
        return {
            "mounted": util.is_mounted(),
            "disk_error": self.disk_error,
            "usage": disk,
            "free_gib": round(disk["free"] / 2**30, 1) if disk else None,
            "used_percent": round(100 * disk["used"] / disk["total"], 1) if disk and disk["total"] else None,
            "smart": sm.get("state"),
            "smart_detail": sm,
            "temperature": sm.get("temperature"),
            "disk_problem": (sm.get("state") in ("Warnung", "FEHLER")) or not util.is_mounted(),
            "last_maintenance": m.get("last_run"),
            "maintenance_state": m.get("state"),
            "maintenance_repo": m.get("repo"),
            "sshd": self.sshd.running,
            "repo": repo.REPO if repo.exists() else None,
            "repo_size": self.archive_status.size,
            "repo_error": self.repo_error or self.archive_status.error,
            "archive_template": self.template(),
            "buffer": buf,
            "buffer_used_gib": round(buf["used"] / 2**30, 2) if buf else None,
            "space": self.usage_summary(),
        }

    def usage_items(self):
        """Archivliste für die Belegung; None, solange sie fehlerhaft ist."""
        return None if self.archive_status.error else list(self.archive_status.items)

    def usage_summary(self, full=False):
        """Belegung; ohne ``full`` nur die Summen (ohne Gruppen und Werte je Archiv)."""
        try:
            snap = usage.tracker.snapshot(self.archive_status.items)
        except Exception as e:
            return {"error": str(e)}
        if not full:
            for k in ("groups", "per_archive", "archives"):
                snap.pop(k, None)
        return snap

    @staticmethod
    def _buffer_state():
        try:
            if util.is_mounted() and transfer.get().ready():
                st = transfer.status()
                return {"size": st["size"], "used": st["used"], "wanted": st["wanted"], "limit": st["limit"]}
        except Exception:
            pass
        return None

    def publish(self):
        """Zustand per MQTT an Home Assistant senden."""
        if not self.mqtt.links:
            return
        try:
            self.mqtt.publish_state(self.server_state(), self.archive_status.status())
        except Exception as e:
            util.log.warning(f"MQTT: {e}")

    def refresh_status(self, force=False):
        """Archivliste, Belegung und HA-Backups neu einlesen und veröffentlichen."""
        try:
            self.archive_status.refresh(force=force)
        except Exception as e:
            util.log.warning(f"Status: {e}")
        usage.tracker.wake()
        try:
            self.ha_status = haagent.status()
        except Exception as e:
            util.log.warning(f"Status HA-Backups: {e}")
        self.publish()

    def _next_maintenance(self):
        hh, mm = (self.opts.get("maintenance_time") or "05:00").split(":")
        now = util.now()
        t = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        return t if t > now else t + dt.timedelta(days=1)

    def scheduler(self):
        """Zeitplan-Schleife: SMART, Sitzungswechsel, Status und tägliche Wartung."""
        next_maint = self._next_maintenance()
        util.log.info(f"Nächste Wartung: {next_maint:%Y-%m-%d %H:%M}")
        next_status = next_smart = 0.0
        sessions = {}
        while not self.stopping.is_set():
            now = time.time()
            if now >= next_smart:
                self.smart = smart.read(disks.resolve(self.disk_value))
                next_smart = now + SMART_INTERVAL
            current = self._session_states()
            if current != sessions:
                if set(sessions) - set(current):
                    next_status = 0
                    transfer.wake()
                sessions = current
                self.publish()
            if now >= next_status:
                self.refresh_status()
                next_status = now + STATUS_INTERVAL
            if util.now() >= next_maint:
                next_maint = self._start_scheduled_maintenance()
            self.wake.wait(10)
            self.wake.clear()

    @staticmethod
    def _session_states():
        return {k: v.get("state") for k, v in repo.sessions().items()} if util.is_mounted() else {}

    def _start_scheduled_maintenance(self):
        self.jobs.start("maintenance", "Geplante Wartung", lambda: self.maintenance())
        next_maint = self._next_maintenance()
        util.log.info(f"Nächste Wartung: {next_maint:%Y-%m-%d %H:%M}")
        return next_maint

    def _take_identity_from_disk_then_mirror_new_keys(self):
        self.sync_identity()
        if not self._open_vault():
            return False
        sshd.ensure_host_keys()
        haapi.token()
        self.sync_identity()
        return True

    def _open_vault(self):
        vault.on_change(store.mirror)
        if vault.prepare() != vault.OPEN:
            util.log.warning("Der Start wartet, bis in der Oberfläche der Hauptschlüssel eingegeben ist "
                             "(Einstellungen → Tresor).")
            if not vault.wait_open(self.stopping):
                return False
        if self.store.move_secrets_to_vault():
            util.log.info("MQTT-Passwörter aus settings.json in den Tresor übernommen.")
        return True

    def run(self):
        """App starten und bis zum Stoppsignal laufen lassen."""
        util.log.info(f"Borg Server {VERSION} startet ({borg_version()}).")
        os.makedirs(util.STATE_DIR, exist_ok=True)
        web.serve(self)
        self.mount()
        if not self._take_identity_from_disk_then_mirror_new_keys():
            self.shutdown()
            return
        util.log.info(f"Host-Key: {sshd.host_key_fingerprint()}")

        self.prepare_repo()
        self._migrate_legacy_options()
        self.apply_clients()
        haagent.configure(self.template, self.refresh_status, self.client_names, self.store.ha_client_names)
        self._migrate_lan_settings()
        haapi.configure(self.ha_lan, self.store.ha_client_for_token, self.store.remember_address)
        haapi.serve()
        haapi.announce()
        downloads.cleanup()

        self.apply_mqtt()

        self.resume_rename()
        threading.Thread(target=self.scheduler, daemon=True, name="scheduler").start()
        threading.Thread(target=usage.tracker.worker, args=(self.usage_items, self.publish, self.stopping), daemon=True,
                         name="usage").start()
        threading.Thread(target=transfer.worker, args=(self.publish, self.stopping), daemon=True,
                         name="transfer").start()
        self.inbox.start(self.stopping)
        self.shellys.start(self.stopping)
        self.fritzbox.start(self.stopping)
        self.started.set()
        self.stopping.wait()
        self.shutdown()

    def ha_lan(self):
        """Nimmt die App HA-Backups aus dem LAN an? Ja, sobald es einen HA-Client auf einem anderen Gerät gibt."""
        return bool(self.store.remote_ha_clients())

    def _migrate_legacy_options(self):
        result = legacyoptions.migrate(self.store)
        if result.imported:
            util.log.info(f"Clients aus der alten App-Konfiguration übernommen: {', '.join(result.imported)}.")
        if result.already_present:
            util.log.info(f"Clients aus der alten App-Konfiguration gibt es schon: {', '.join(result.already_present)}.")
        for name, reason in result.failed.items():
            util.log.warning(f"Client „{name}“ aus der alten App-Konfiguration nicht übernommen: {reason} "
                             "Die Option „clients“ bleibt deshalb stehen.")
        if result.removed and result.write_failed:
            util.log.warning(f"Alte App-Optionen ließen sich nicht entfernen: {', '.join(result.removed)}.")
        elif result.removed:
            util.log.info(f"Alte App-Optionen entfernt: {', '.join(result.removed)}.")

    def _migrate_lan_settings(self):
        moved = self.store.migrate_lan_settings()
        if moved:
            util.log.info(f"Adressfilter „Andere Home Assistants“ an die HA-Clients übertragen: {', '.join(moved)}.")

    def mqtt_brokers(self):
        """Eingeschaltete Broker mit Zugang und Datenauswahl (ID -> Broker); der des Supervisors, wenn vorhanden."""
        brokers = {}
        for broker in self.store.settings()["mqtt_brokers"]:
            if not broker["enabled"]:
                continue
            connection = self._broker_connection(broker)
            if connection:
                brokers[broker["id"]] = {"name": broker["name"], "connection": connection,
                                         "selection": mqttbrokers.selection(broker)}
        return brokers

    @staticmethod
    def _broker_connection(broker):
        if broker["source"] != mqttbrokers.SOURCE_SUPERVISOR:
            return mqttbrokers.connection(broker)
        connection = supervisor.mqtt()
        if not connection:
            util.log.info("MQTT: Home Assistant hat keinen Broker (Mosquitto fehlt?), übersprungen.")
        return connection

    def apply_mqtt(self):
        """Verbindungen an die Broker-Einstellungen angleichen (nur geänderte Broker verbinden sich neu)."""
        brokers = self.mqtt_brokers()
        for broker in brokers.values():
            groups = ", ".join(mqttbrokers.DATA_GROUPS[g] for g in broker["selection"]["data"]) or "nichts"
            util.log.info(f"MQTT: {broker['name']} ({broker['connection']['host']}), Daten: {groups}.")
        if not brokers:
            util.log.info("Kein MQTT-Broker eingeschaltet oder verfügbar, Geräte in Home Assistant werden nicht angelegt.")
        self.mqtt.apply(brokers, sorted(c["name"] for c in self.store.clients()))

    def shutdown(self):
        """sshd, borg, Belegung und MQTT beenden, Platte aushängen."""
        util.log.info("Stoppe ...")
        self.sshd.stop()
        self.inbox.stop()
        self._stop_borg()
        usage.tracker.close(pause=True)
        self.mqtt.stop()
        try:
            disks.umount()
        except disks.DiskError as e:
            util.log.warning(str(e))


def main():
    """Einstieg: App starten, SIGTERM/SIGINT beenden sie."""
    util.setup_logging()
    app = App()
    signal.signal(signal.SIGTERM, lambda *a: app.stopping.set())
    signal.signal(signal.SIGINT, lambda *a: app.stopping.set())
    app.run()


if __name__ == "__main__":
    main()
