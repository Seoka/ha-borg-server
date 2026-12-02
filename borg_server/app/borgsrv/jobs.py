# SPDX-License-Identifier: GPL-3.0-or-later
"""Hintergrundarbeiten der App, die die Oberfläche anzeigt (Wartung, Löschen, Umbenennen, Formatieren)."""

import threading
import uuid

from . import util

KEEP_FINISHED_JOBS = 20
RUNNING = "läuft"


class Job:
    """Hintergrundarbeit, die die Oberfläche anzeigt (Wartung, Löschen, Umbenennen, Formatieren)."""

    def __init__(self, kind, label):
        self.id = uuid.uuid4().hex[:8]
        self.kind = kind
        self.label = label
        self.state = RUNNING
        self.message = ""
        self.started = util.iso(util.now())
        self.ended = None
        self.waiting = None

    def view(self):
        """Job für die Oberfläche."""
        return {k: getattr(self, k) for k in ("id", "kind", "label", "state", "message", "started", "ended", "waiting")}


class Jobs:
    """Laufende und zuletzt beendete Jobs; je Art läuft höchstens einer."""

    def __init__(self, on_change):
        self._jobs = {}
        self._on_change = on_change
        self._job_of_thread = threading.local()

    def all(self):
        """Alle bekannten Jobs."""
        return list(self._jobs.values())

    def get(self, job_id):
        """Job mit dieser ID oder None."""
        return self._jobs.get(job_id)

    def is_running(self, kind):
        """Läuft gerade ein Job dieser Art?"""
        return any(j.kind == kind and j.state == RUNNING for j in self.all())

    def start(self, kind, label, fn):
        """``fn`` im Hintergrund als Job laufen lassen; läuft schon einer dieser Art, diesen zurückgeben."""
        running = [j for j in self.all() if j.state == RUNNING and j.kind == kind]
        if running:
            return running[0]
        job = Job(kind, label)
        self._jobs[job.id] = job
        threading.Thread(target=self._run, args=(job, fn), daemon=True, name=f"job-{kind}").start()
        self._forget_old_jobs()
        return job

    def _run(self, job, fn):
        self._job_of_thread.job = job
        try:
            job.message = fn() or "fertig"
            job.state = "ok"
        except Exception as e:
            job.state = "fehler"
            job.message = str(e)
            util.log.warning(f"{job.label}: {e}")
        job.ended = util.iso(util.now())
        self._on_change()

    def _forget_old_jobs(self):
        finished = [j.id for j in self.all() if j.state != RUNNING]
        for jid in finished[:-KEEP_FINISHED_JOBS]:
            self._jobs.pop(jid, None)

    def report_waiting(self, why):
        """Am Job des aufrufenden Threads anzeigen, worauf er wartet (None: wartet nicht mehr)."""
        job = getattr(self._job_of_thread, "job", None)
        if job is not None and job.waiting != why:
            job.waiting = why
            self._on_change()
