# SPDX-License-Identifier: GPL-3.0-or-later
"""Nachgebaute Shelly (Gen2+ RPC über HTTP) für Tests, ohne echtes Gerät.

Kann Einstellungen, Skripte, Zeitpläne, Webhooks, KVS, ``Sys.CreateBackup`` (auf Wunsch mit AES und
Schlüssel, wenn 7-Zip da ist) mit Bau beim nächsten Start, ``Shelly.Reboot`` (eine Weile nicht erreichbar;
wie beim echten Gerät ist ein Backup nach dem übernächsten Start wieder weg) und ``/backup.zip``.
Als Programm: ``python3 fakeshelly.py --port 8081 [--name …] [--no-backup] [--output-on]``;
``POST /fake`` mit JSON ändert den Zustand (z. B. ``{"cfg_rev": 12, "output": true}``).
"""

import argparse
import io
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeShelly:
    """Eine Shelly auf 127.0.0.1:``port`` (0 = freier Port)."""

    def __init__(self, port=0, name="Küche Schalter", model="S3SW-001X16EU", supports_backup=True,
                 reboot_seconds=0.5, host="127.0.0.1"):
        self.host = host
        self.name = name
        self.model = model
        self.supports_backup = supports_backup
        self.reboot_seconds = reboot_seconds
        self.cfg_rev = 7
        self.output = False
        self.apower = 0.0
        self.backup_requested = False
        self.backup_created = None
        self.backup_key = None
        self.backup_fails = False
        self.boots = 0
        self.calls = []
        self.scripts = {1: ("Licht aus", "Shelly.call('Switch.Set', {id: 0, on: false});\n" * 200)}
        self.kvs = {"modus": "nacht"}
        self._lock = threading.Lock()
        self._server = None
        self._port = port
        self._booted_at = time.monotonic() - 1000
        self.start()

    @property
    def address(self):
        """Adresse wie im Client: IP:Port."""
        return f"{self.host}:{self._port}"

    def start(self):
        """Erreichbar werden (wie nach dem Einschalten)."""
        self._server = ThreadingHTTPServer((self.host, self._port), _handler_for(self))
        self._server.daemon_threads = True
        self._port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self):
        """Nicht mehr erreichbar (wie ausgeschaltet)."""
        server, self._server = self._server, None
        if server:
            server.shutdown()
            server.server_close()

    def reboot(self):
        """Neustart: kurz weg, beim Start wird ein angefordertes Backup gebaut."""
        def restart():
            time.sleep(0.1)
            self.stop()
            time.sleep(self.reboot_seconds)
            with self._lock:
                self.boots += 1
                if self.backup_requested:
                    self.backup_requested = False
                    self.backup_created = None if self.backup_fails else int(time.time()) + self.boots
                else:
                    self.backup_created = None
                self._booted_at = time.monotonic()
            self.start()
        threading.Thread(target=restart, daemon=True).start()

    def backup_files(self):
        """Dateien im Backup: Name -> Inhalt."""
        return {
            "manifest.json": json.dumps({"model": self.model, "app_name": "Mini1", "encrypt": bool(self.backup_key)}),
            "conf9.json": json.dumps({"sta": {"ssid": "Heimnetz", "pass": "geheim"}, "cfg_rev": self.cfg_rev}),
            "counter_total_0": "\x00\x01binär",
        }

    def backup_zip(self):
        """Inhalt des zuletzt gebauten Backups (mit Schlüssel AES-128 wie beim echten Gerät)."""
        if self.backup_key and seven_zip():
            return self._encrypted_zip()
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            for name, content in self.backup_files().items():
                z.writestr(name, content, compress_type=zipfile.ZIP_STORED if name == "manifest.json" else zipfile.ZIP_DEFLATED)
        return data.getvalue()

    def _encrypted_zip(self):
        folder = tempfile.mkdtemp()
        try:
            for name, content in self.backup_files().items():
                with open(os.path.join(folder, name), "w") as f:
                    f.write(content)
            out = os.path.join(folder, "backup.zip")
            subprocess.run([seven_zip(), "a", "-bd", "-tzip", "-mem=AES128", f"-p{self.backup_key}", out,
                            *self.backup_files()], cwd=folder, check=True, capture_output=True)
            with open(out, "rb") as f:
                return f.read()
        finally:
            shutil.rmtree(folder)

    def status(self):
        """Antwort auf Shelly.GetStatus."""
        return {"switch:0": {"id": 0, "output": self.output, "apower": self.apower}, "sys": self.sys_status()}

    def sys_status(self):
        """Antwort auf Sys.GetStatus."""
        status = {"cfg_rev": self.cfg_rev, "uptime": int(time.monotonic() - self._booted_at)}
        if self.supports_backup:
            status["backup"] = {"created": self.backup_created} if self.backup_created else {}
            if self.backup_fails and self.boots:
                status["backup"]["error"] = "failed"
        return status

    def call(self, method, params):
        """RPC-Aufruf ausführen; liefert (result, error)."""
        self.calls.append(method)
        handler = {
            "Shelly.GetDeviceInfo": lambda: {"id": "shellyplus1-" + self.name.lower().replace(" ", ""), "name": self.name,
                                             "model": self.model, "gen": 3, "ver": "1.7.1", "app": "Mini1",
                                             "auth_en": False},
            "Shelly.GetConfig": lambda: {"sys": {"device": {"name": self.name}}, "wifi": {"sta": {"ssid": "Heimnetz"}}},
            "Shelly.GetStatus": self.status,
            "Sys.GetStatus": self.sys_status,
            "Script.List": lambda: {"scripts": [{"id": i, "name": n, "enable": True} for i, (n, _) in self.scripts.items()]},
            "Script.GetCode": lambda: self._script_code(params),
            "Schedule.List": lambda: {"jobs": [], "rev": 0},
            "Webhook.List": lambda: {"hooks": [], "rev": 0},
            "KVS.GetMany": lambda: {"items": [{"key": k, "etag": "x", "value": v} for k, v in self.kvs.items()],
                                    "offset": 0, "total": len(self.kvs)},
            "Sys.CreateBackup": lambda: self._create_backup(params),
            "Shelly.Reboot": lambda: self.reboot() or None,
        }.get(method)
        if not handler:
            return None, {"code": 404, "message": f"No handler for {method}"}
        if method == "Sys.CreateBackup" and not self.supports_backup:
            return None, {"code": 404, "message": f"No handler for {method}"}
        return handler(), None

    def _create_backup(self, params):
        self.backup_requested = True
        self.backup_key = secrets.token_urlsafe(16) if params.get("encrypt") else None
        return {"key": self.backup_key, "restart_required": True} if self.backup_key else {"restart_required": True}

    def _script_code(self, params):
        code = self.scripts[params["id"]][1].encode()
        offset, length = params.get("offset", 0), params.get("len", 2048)
        chunk = code[offset:offset + length]
        return {"data": chunk.decode(), "left": len(code) - offset - len(chunk)}

    def apply(self, changes):
        """Zustand ändern (für Tests und ``POST /fake``)."""
        for key, value in changes.items():
            if key in ("cfg_rev", "output", "apower", "supports_backup", "backup_fails", "name", "reboot_seconds"):
                setattr(self, key, value)


def seven_zip():
    """Pfad zu 7-Zip, oder None (dann baut die Fake-Shelly unverschlüsselte ZIPs)."""
    return shutil.which("7zz") or shutil.which("7z")


def _handler_for(device):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, body, content_type="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/backup.zip":
                if not device.supports_backup or not device.backup_created:
                    return self._send(404, b"")
                return self._send(200, device.backup_zip(), "application/zip")
            return self._send(404, b"")

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.path == "/fake":
                device.apply(body)
                return self._send(200, b"{}")
            result, error = device.call(body.get("method"), body.get("params") or {})
            answer = {"id": body.get("id"), "src": "fake"}
            answer.update({"error": error} if error else {"result": result})
            return self._send(200, json.dumps(answer).encode())

    return Handler


def main():
    """Als Programm: eine Fake-Shelly bis Strg+C."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--name", default="Küche Schalter")
    parser.add_argument("--no-backup", action="store_true")
    parser.add_argument("--output-on", action="store_true")
    parser.add_argument("--reboot-seconds", type=float, default=20)
    args = parser.parse_args()
    device = FakeShelly(args.port, args.name, supports_backup=not args.no_backup, reboot_seconds=args.reboot_seconds,
                        host=args.host)
    device.output = args.output_on
    print(f"Fake-Shelly „{args.name}“ auf {args.host}:{args.port}", flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
