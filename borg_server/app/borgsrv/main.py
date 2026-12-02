# SPDX-License-Identifier: GPL-3.0-or-later
"""Einstiegspunkt: Platte einhängen, sshd, Zeitpläne, MQTT und Oberfläche."""

import datetime as dt
import os
import signal
import threading
import time
import uuid
from contextlib import contextmanager

from . import (
    borgops,
    disks,
    downloads,
    haagent,
    identity,
    mqtt,
    naming,
    repo,
    smart,
    sshd,
    store,
    supervisor,
    transfer,
    util,
    web,
)
from .usage import usage

VERSION = os.environ.get("APP_VERSION", "dev")
STATUS_INTERVAL = int(os.environ.get("STATUS_INTERVAL", "600"))
SMART_INTERVAL = int(os.environ.get("SMART_INTERVAL", "1800"))


def borg_version():
    r = util.run(["borg", "--version"])
    return r.stdout.strip() or "borg nicht gefunden"


class Job:
    def __init__(self, kind, label):
        self.id = uuid.uuid4().hex[:8]
        self.kind = kind
        self.label = label
        self.state = "läuft"
        self.message = ""
        self.started = util.iso(util.now())
        self.ended = None
        self.waiting = None

    def view(self):
        return {k: getattr(self, k) for k in ("id", "kind", "label", "state", "message", "started", "ended", "waiting")}


class App:
    def __init__(self):
        self.opts = util.options()
        self.disk_value = self.opts.get("disk") or ""
        self.store = store.Store()
        self.repos = borgops.Repos(self.store)
        self.sshd = sshd.Sshd()
        self.mqtt = None
        self.disk_error = None
        self.disk_lock = threading.Lock()     # Einhängen/Formatieren
        self.maint_lock = threading.Lock()    # Wartung
        self.repo_error = None
        self.jobs = {}
        self.stopping = threading.Event()
        self.wake = threading.Event()
        self.smart = {"state": "unbekannt"}
        self.ha_status = {}
        self._local = threading.local()     # laufender Job je Thread (für „wartet auf Repo“)

    # Platte --------------------------------------------------------------
    def mount(self):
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
            self.sshd.stop()            # neuer Host-Key: sshd neu starten
            self.apply_clients()
            haagent.announce()
            self.restart_mqtt()
        elif keep == "data":
            identity.save(force=True)
            util.log.info("Identität dieser Installation auf die Platte geschrieben (aus der Oberfläche).")
        else:
            raise ValueError("keep: disk oder data")
        self.refresh_status()

    def template(self):
        return self.store.settings()["archive_template"]

    def client_names(self):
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
        except Exception as e:  # noqa: BLE001 - in der Oberfläche zeigen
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
        with self.disk_lock:
            util.log.info("Formatieren angefordert, stoppe sshd und hänge die Platte aus.")
            self.sshd.stop()
            store.write_authorized_keys([], False)
            self._stop_borg()
            usage.close(pause=True)
            if util.is_mounted():
                disks.umount()
            try:
                disks.format_disk(self.disk_value, unchecked, filesystem, label)
            finally:
                usage.resume()
                self.mount()
                self.sync_identity()
                self.prepare_repo()
                self.apply_clients()
            self.repos.refresh(force=True)

    # Jobs ----------------------------------------------------------------
    def start_job(self, kind, label, fn):
        running = [j for j in self.jobs.values() if j.state == "läuft" and j.kind == kind]
        if running:
            return running[0]
        job = Job(kind, label)
        self.jobs[job.id] = job

        def runner():
            self._local.job = job
            try:
                job.message = fn() or "fertig"
                job.state = "ok"
            except Exception as e:  # noqa: BLE001 - Fehler in die Oberfläche geben
                job.state = "fehler"
                job.message = str(e)
                util.log.warning(f"{label}: {e}")
            job.ended = util.iso(util.now())
            self.publish()

        threading.Thread(target=runner, daemon=True, name=f"job-{kind}").start()
        # Alte Jobs aufräumen
        for jid in [j.id for j in self.jobs.values() if j.state != "läuft"][:-20]:
            self.jobs.pop(jid, None)
        return job

    def _waiting(self, why):
        job = getattr(self._local, "job", None)
        if job is not None and job.waiting != why:
            job.waiting = why
            self.publish()

    @contextmanager
    def repo_turn(self):
        """Das Repo für die App: warten (sichtbar am Job), bis Übertragung, Wartung oder ein direkt
        schreibender Client fertig ist."""
        self._waiting("wartet auf Repo")
        with repo.write_lock:
            while any(v.get("mode") == "direkt" and v.get("state") in ("verbunden", "sichert")
                      for v in repo.sessions().values()):
                time.sleep(5)
            self._waiting(None)
            yield

    def maintenance(self, names=None, only_check=False, force_check=False):
        """prune je Client nach seinen Regeln, danach compact und (am Prüftag) check des Repos."""
        with self.maint_lock:
            if not util.is_mounted() or not repo.exists():
                raise RuntimeError("Platte oder Repo fehlt.")
            self._waiting("wartet auf Übertragung aus dem Puffer")
            transfer.drain(self.publish, timeout=600)   # Gepuffertes zuerst ins Repo, damit prune alles sieht
            settings = self.store.settings()
            clients = [c for c in self.store.clients() if names is None or c["name"] in names]
            results, problems, steps = [], [], []
            with self.repo_turn():
                if not only_check:
                    archives = repo.archives(force=True, template=settings["archive_template"],
                                             clients=self.client_names())
                    for c in clients:
                        results.append(borgops.prune(c, archives))
                    err = borgops.compact()
                    if err == borgops.DEFERRED:
                        steps.append("compact verschoben")
                    elif err:
                        problems.append(err)
                    else:
                        steps.append("compact")
                today = util.now().strftime("%a").lower()[:3]
                if only_check or force_check or settings["check"] in ("daily", today):
                    err = borgops.check(settings["check_data"])
                    if err:
                        problems.append(err)
                    else:
                        steps.append("check")
            repo.invalidate()
            repo_result = {"state": "fehler" if problems else "ok", "message": "; ".join(problems),
                           "steps": steps, "at": util.iso(util.now())}
            data = borgops.save_maintenance(results, repo_result)
            self.repos.refresh(force=True)
            bad = [r["name"] for r in results if r["state"] == "fehler"] + (["Repo"] if problems else [])
            util.log.info(f"Wartung beendet: {data['state']}")
            return f"Fehler bei: {', '.join(bad)}" if bad else "ok"

    def resume_rename(self):
        """Archive, die nicht zum aktuellen Schema passen (Umbenennen abgebrochen), nach früheren Schemata umbenennen."""
        if not util.is_mounted() or not repo.exists():
            return
        cur = self.template()
        try:
            items = repo.archives(force=True, template=cur, clients=self.client_names())
        except repo.RepoError as e:
            util.log.warning(f"Schema prüfen: {e}")
            return
        stray = [a["name"] for a in items if not a.get("client")]
        if not stray:
            return
        history = self.store.settings().get("template_history", [])
        candidates = [t for t in dict.fromkeys(history + [naming.DEFAULT_TEMPLATE, naming.OLD_DEFAULT]) if t != cur]
        todo = []
        for t in candidates:
            try:
                if any(naming.owner(t, n, self.client_names()) for n in stray):
                    todo.append(t)
            except naming.TemplateError:
                continue
        if not todo:
            util.log.warning(f"{len(stray)} Archiv(e) passen zu keinem bekannten Schema, Namen bleiben.")
            return
        util.log.info(f"{len(stray)} Archiv(e) haben noch ein früheres Schema; Umbenennen wird fortgesetzt.")

        def run():
            return "; ".join(self.rename_archives(t) for t in todo)
        self.start_job("rename", "Archive umbenennen (fortgesetzt)", run)

    def rename_archives(self, old_template):
        self._waiting("wartet auf Übertragung aus dem Puffer")
        if not transfer.drain(self.publish):
            util.log.warning("Umbenennen: es sind noch Stände im Puffer (Sitzungen laufen); diese behalten ihren Namen.")
        with self.repo_turn():
            n = repo.rename_all(self.template(), old_template=old_template, clients=self.client_names())
        self.refresh_status(force=True)
        return f"{n} Archiv(e) umbenannt"

    def delete_archives(self, names, compact=False):
        """Gewählte Archive löschen (aus der Oberfläche), auf Wunsch gleich compact."""
        with self.maint_lock:
            if not util.is_mounted() or not repo.exists():
                raise RuntimeError("Platte oder Repo fehlt.")
            with self.repo_turn():
                have = {a["name"] for a in repo.archives(force=True, template=self.template(),
                                                         clients=self.client_names())}
                gone = [n for n in names if n in have]
                util.log.info(f"Löschen aus der Oberfläche: {len(gone)} Archiv(e)")
                for i in range(0, len(gone), 50):
                    r = repo.write(["delete", repo.REPO, *gone[i:i + 50]], timeout=6 * 3600)
                    if r.returncode != 0:
                        repo.invalidate()
                        raise RuntimeError(f"Löschen: {repo.short_error(r)}")
                msg = f"{len(gone)} gelöscht"
                if compact and gone:
                    err = borgops.compact()
                    if err == borgops.DEFERRED:
                        msg += ", Platz wird bei der nächsten Wartung freigegeben (gerade laufen Sicherungen)"
                    elif err:
                        msg += f"; {err}"
                    else:
                        msg += ", Platz freigegeben"
                elif gone:
                    msg += ", Platz wird bei der nächsten Wartung freigegeben"
            repo.invalidate()
            self.refresh_status(force=True)
            return msg

    def on_command(self, cmd):
        if cmd == "maintenance":
            self.start_job("maintenance", "Wartung", lambda: self.maintenance())
        elif cmd == "check":
            self.start_job("maintenance", "Prüfung", lambda: self.maintenance(only_check=True))

    # Status --------------------------------------------------------------
    def server_state(self):
        usage = None
        if util.is_mounted():
            st = os.statvfs(util.MOUNT_POINT)
            total = st.f_blocks * st.f_frsize
            free = st.f_bavail * st.f_frsize
            usage = {"total": total, "free": free, "used": total - st.f_bfree * st.f_frsize}
        m = util.read_json(borgops.MAINT_FILE, {})
        sm = self.smart
        buf = self._buffer_state()
        return {
            "mounted": util.is_mounted(),
            "disk_error": self.disk_error,
            "usage": usage,
            "free_gib": round(usage["free"] / 2**30, 1) if usage else None,
            "used_percent": round(100 * usage["used"] / usage["total"], 1) if usage and usage["total"] else None,
            "smart": sm.get("state"),
            "smart_detail": sm,
            "temperature": sm.get("temperature"),
            "disk_problem": (sm.get("state") in ("Warnung", "FEHLER")) or not util.is_mounted(),
            "last_maintenance": m.get("last_run"),
            "maintenance_state": m.get("state"),
            "maintenance_repo": m.get("repo"),
            "sshd": self.sshd.running,
            "repo": repo.REPO if repo.exists() else None,
            "repo_size": self.repos.size,
            "repo_error": self.repo_error or self.repos.error,
            "archive_template": self.template(),
            "buffer": buf,
            "buffer_used_gib": round(buf["used"] / 2**30, 2) if buf else None,
            "space": self.usage_summary(),
        }

    def usage_items(self):
        return None if self.repos.error else list(self.repos.items)

    def usage_summary(self, full=False):
        try:
            snap = usage.snapshot(self.repos.items)
        except Exception as e:  # noqa: BLE001 - nur Anzeige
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
        except Exception:  # noqa: BLE001 - nur Anzeige
            pass
        return None

    def publish(self):
        if self.mqtt:
            try:
                self.mqtt.publish_state(self.server_state(), self.repos.status())
            except Exception as e:  # noqa: BLE001
                util.log.warning(f"MQTT: {e}")

    def refresh_status(self, force=False):
        try:
            self.repos.refresh(force=force)
        except Exception as e:  # noqa: BLE001
            util.log.warning(f"Status: {e}")
        usage.wake()
        try:
            self.ha_status = haagent.status()
        except Exception as e:  # noqa: BLE001
            util.log.warning(f"Status HA-Backups: {e}")
        self.publish()

    # Zeitpläne -----------------------------------------------------------
    def _next_maintenance(self):
        hh, mm = (self.opts.get("maintenance_time") or "05:00").split(":")
        now = util.now()
        t = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        return t if t > now else t + dt.timedelta(days=1)

    def scheduler(self):
        next_maint = self._next_maintenance()
        util.log.info(f"Nächste Wartung: {next_maint:%Y-%m-%d %H:%M}")
        next_status = next_smart = 0.0
        active = {}
        while not self.stopping.is_set():
            now = time.time()
            if now >= next_smart:
                self.smart = smart.read(disks.resolve(self.disk_value))
                next_smart = now + SMART_INTERVAL
            # Laufende Backups sofort melden; endet eins, neu einlesen
            cur = {k: v.get("state") for k, v in repo.sessions().items()} if util.is_mounted() else {}
            if cur != active:
                if set(active) - set(cur):
                    next_status = 0
                    transfer.wake()     # Sitzung zu Ende: Puffer gleich übertragen
                active = cur
                self.publish()
            if now >= next_status:
                self.refresh_status()
                next_status = now + STATUS_INTERVAL
            if util.now() >= next_maint:
                self.start_job("maintenance", "Geplante Wartung", lambda: self.maintenance())
                next_maint = self._next_maintenance()
                util.log.info(f"Nächste Wartung: {next_maint:%Y-%m-%d %H:%M}")
            self.wake.wait(10)
            self.wake.clear()

    # Start/Stopp ---------------------------------------------------------
    def run(self):
        util.log.info(f"Borg Server {VERSION} startet ({borg_version()}).")
        os.makedirs(util.STATE_DIR, exist_ok=True)
        web.serve(self)
        self.mount()
        # Erst einhängen, dann Identität abgleichen: an einem neuen Host kommen
        # Host-Keys, Clients und Einstellungen von der Platte.
        self.sync_identity()
        sshd.ensure_host_keys()
        haagent.token()
        self.sync_identity()      # neu erzeugte Keys bzw. Token gleich auf die Platte
        util.log.info(f"Host-Key: {sshd.host_key_fingerprint()}")

        self.prepare_repo()
        self.apply_clients()
        haagent.configure(self.template, self.refresh_status, self.client_names, self.ha_lan)
        haagent.serve()
        haagent.announce()
        downloads.cleanup()

        self.start_mqtt()

        self.resume_rename()
        threading.Thread(target=self.scheduler, daemon=True, name="scheduler").start()
        threading.Thread(target=usage.worker, args=(self.usage_items, self.publish, self.stopping), daemon=True,
                         name="usage").start()
        threading.Thread(target=transfer.worker, args=(self.publish, self.stopping), daemon=True,
                         name="transfer").start()
        self.stopping.wait()
        self.shutdown()

    def ha_lan(self):
        s = self.store.settings()
        try:
            nets = store.lan_networks(s.get("ha_lan_from"))
        except ValueError:
            return False, []
        return bool(s.get("ha_lan")), nets

    def start_mqtt(self):
        """Eigener Broker aus den Einstellungen, sonst der vom Supervisor."""
        own = store.mqtt_config(self.store.settings())
        cfg = own or supervisor.mqtt()
        if cfg:
            if own:
                util.log.info(f"MQTT: eigener Broker {own['host']}:{own['port']}.")
            self.mqtt = mqtt.Mqtt(cfg, self.on_command, VERSION)
            self.mqtt.repo_names = sorted(c["name"] for c in self.store.clients())
            self.mqtt.start()
        else:
            self.mqtt = None
            util.log.info("Kein MQTT-Broker verfügbar, Geräte in Home Assistant werden nicht angelegt.")

    def restart_mqtt(self):
        if self.mqtt:
            try:
                self.mqtt.stop()
            except Exception as e:  # noqa: BLE001 - alter Broker ist egal
                util.log.info(f"MQTT beenden: {e}")
        self.start_mqtt()

    def shutdown(self):
        util.log.info("Stoppe ...")
        self.sshd.stop()
        self._stop_borg()
        usage.close(pause=True)
        if self.mqtt:
            self.mqtt.stop()
        try:
            disks.umount()
        except disks.DiskError as e:
            util.log.warning(str(e))


def main():
    util.setup_logging()
    app = App()
    signal.signal(signal.SIGTERM, lambda *a: app.stopping.set())
    signal.signal(signal.SIGINT, lambda *a: app.stopping.set())
    app.run()


if __name__ == "__main__":
    main()
