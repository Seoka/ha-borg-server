# SPDX-License-Identifier: GPL-3.0-or-later
"""Läuft im HA-Container: Onboarding, Erkennung bestätigen, Backup in Borg, Download, Löschen."""

import asyncio
import hashlib
import io
import json
import os
import sys
import tarfile
import time

import aiohttp

HA = "http://127.0.0.1:8123"
CID = "http://127.0.0.1:8123/"


def backup_json_without_protected(data):
    """backup.json ohne „protected“: HA schreibt die Datei beim Ver- und Entschlüsseln neu."""
    meta = json.loads(data)
    meta.pop("protected", None)
    return json.dumps(meta, sort_keys=True).encode()


def content(path):
    """Einträge des Backups und Prüfsummen aller Dateien in den inneren Archiven."""
    out, names = {}, []
    with tarfile.open(path) as t:
        for m in t:
            names.append(m.name)
            data = t.extractfile(m).read() if m.isfile() else b""
            if m.name.lstrip("./") == "backup.json":
                data = backup_json_without_protected(data)
            if m.name.endswith((".tar.gz", ".tar")):
                with tarfile.open(fileobj=io.BytesIO(data)) as inner:
                    for im in inner:
                        if im.isfile():
                            out[f"{m.name}:{im.name}"] = hashlib.sha256(inner.extractfile(im).read()).hexdigest()
            else:
                out[m.name] = hashlib.sha256(data).hexdigest()
    return names, out


def differences(path_a, path_b):
    """Kurzbeschreibung, worin sich zwei Backups unterscheiden (für die Fehlermeldung)."""
    (names_a, files_a), (names_b, files_b) = content(path_a), content(path_b)
    changed = sorted(k for k in files_a.keys() | files_b.keys() if files_a.get(k) != files_b.get(k))
    return {"einträge": names_a == names_b or (names_a, names_b), "dateien": changed[:10]}


def ok(msg):
    print(f"OK   {msg}", flush=True)


def die(msg):
    print(f"FAIL {msg}", flush=True)
    sys.exit(1)


RESTART = "--nach-neustart" in sys.argv
BACKUP_KEY = os.environ.get("E2E_BACKUP_KEY") or None
SECURETAR_MAGIC = b"SecureTar"


def inner_archives_encrypted(path):
    """Sind alle inneren Archive des Backups verschlüsselt (SecureTar)?"""
    with tarfile.open(path) as t:
        inner = [t.extractfile(m).read(len(SECURETAR_MAGIC)) for m in t if m.name.endswith((".tar.gz", ".tar"))]
    return bool(inner) and all(head == SECURETAR_MAGIC for head in inner)


async def encrypt_only_for_borg(call, agent):
    """HA-Backup-Einstellungen: Schlüssel setzen, Borg verschlüsselt, lokal unverschlüsselt (HA verschlüsselt beim Hochladen)."""
    await call({"type": "backup/config/update", "create_backup": {"password": BACKUP_KEY},
                "agents": {agent: {"protected": True}, "backup.local": {"protected": False}}})


async def wait_until_entry_saved(entry_id):
    """HA speichert neue Einträge erst nach einer Sekunde; ein Backup davor enthält den Eintrag nicht."""
    for _ in range(30):
        try:
            if entry_id in open("/config/.storage/core.config_entries").read():
                return
        except FileNotFoundError:
            pass
        await asyncio.sleep(1)
    die("Eintrag nicht in .storage/core.config_entries gespeichert")


async def wait_ha(s):
    for _ in range(180):
        try:
            async with s.get(f"{HA}/api/onboarding") as r:
                if r.status == 200:
                    return
        except aiohttp.ClientError:
            pass
        await asyncio.sleep(1)
    die("HA startet nicht")


async def login(s):
    flow = None
    for _ in range(60):
        try:
            async with s.post(f"{HA}/auth/login_flow", json={
                    "client_id": CID, "handler": ["homeassistant", None], "redirect_uri": CID}) as r:
                flow = await r.json()
            break
        except aiohttp.ClientError:
            await asyncio.sleep(2)
    async with s.post(f"{HA}/auth/login_flow/{flow['flow_id']}", json={
            "client_id": CID, "username": "test", "password": "test-test-test"}) as r:
        code = (await r.json())["result"]
    async with s.post(f"{HA}/auth/token", data={
            "grant_type": "authorization_code", "code": code, "client_id": CID}) as r:
        return (await r.json())["access_token"]


async def after_restore(s):
    """Nach dem Wiederherstellen aus Borg: Stand von vorher da? Dann Backup löschen."""
    if open("/config/marker.txt").read() != "eins":
        die("Wiederherstellung aus Borg: alter Stand fehlt")
    ok("Wiederherstellen aus Borg: HA startet mit dem gesicherten Stand")
    st = json.load(open("/tmp/e2e.json"))
    token = await login(s)
    async with s.ws_connect(f"{HA}/api/websocket") as ws:
        await ws.receive_json()
        await ws.send_json({"type": "auth", "access_token": token})
        await ws.receive_json()
        n = 0

        async def call(msg):
            nonlocal n
            n += 1
            await ws.send_json({"id": n, **msg})
            while True:
                m = await ws.receive_json()
                if m.get("id") == n and m["type"] == "result":
                    if not m["success"]:
                        die(f"{msg['type']}: {m['error']}")
                    return m["result"]

        started = time.monotonic()
        entry_states = []
        seconds_until_location_lists_backup_after_start = 90
        for _ in range(seconds_until_location_lists_backup_after_start):
            entries = await call({"type": "config_entries/get", "domain": "borg_server"})
            entry_states.append((round(time.monotonic() - started), [e["state"] for e in entries]))
            info = await call({"type": "backup/info"})
            if any(b["backup_id"] == st["bid"] and st["agent"] in b.get("agents", {}) for b in info["backups"]):
                break
            await asyncio.sleep(1)
        else:
            agents_info = await call({"type": "backup/agents/info"})
            die(f"Backup nach dem Wiederherstellen nicht im Speicherort gelistet: backups={info['backups']} "
                f"agent_errors={info.get('agent_errors')} agents={agents_info} entries={entry_states}")
        ok(f"nach dem Wiederherstellen gelistet nach {time.monotonic() - started:.0f} s "
           f"(Eintrag: {entry_states[0]} … {entry_states[-1]})")
        await call({"type": "backup/delete", "backup_id": st["bid"]})
        info = await call({"type": "backup/info"})
        if any(b["backup_id"] == st["bid"] for b in info["backups"]):
            die("nach dem Löschen noch da")
        if info.get("agent_errors"):
            die(f"Fehler der Speicherorte: {info['agent_errors']}")
        ok("Löschen über HA blendet das Backup dort aus")


async def after_restart(s):
    """Nach einem Neustart: Anmelden, Speicherort muss wieder da sein."""
    token = await login(s)
    async with s.ws_connect(f"{HA}/api/websocket") as ws:
        await ws.receive_json()
        await ws.send_json({"type": "auth", "access_token": token})
        await ws.receive_json()
        n = 0

        async def call(msg):
            nonlocal n
            n += 1
            await ws.send_json({"id": n, **msg})
            while True:
                m = await ws.receive_json()
                if m.get("id") == n and m["type"] == "result":
                    return m.get("result") if m["success"] else None

        agents, errs = [], None
        for _ in range(60):
            info = await call({"type": "backup/info"})
            ag = await call({"type": "backup/agents/info"})
            if info is not None and ag is not None:
                errs = info.get("agent_errors") or {}
                agents = [a["agent_id"] for a in ag["agents"]]
                if any(a.startswith("borg_server.") for a in agents) and not errs:
                    ok("nach HA-Neustart: Speicherort wieder da, keine Fehler")
                    return
            await asyncio.sleep(1)
        die(f"nach Neustart: {agents} {errs}")


async def restore_while_ha_drops_connection_to_restart(call, bid, agent):
    try:
        await call({"type": "backup/restore", "backup_id": bid, "agent_id": agent,
                    "restore_database": True, "restore_homeassistant": True,
                    **({"password": BACKUP_KEY} if BACKUP_KEY else {})})
    except Exception:
        return


async def main():
    async with aiohttp.ClientSession() as s:
        if RESTART:
            await wait_ha(s)
            return await after_restart(s)
        if "--nach-restore" in sys.argv:
            await wait_ha(s)
            return await after_restore(s)
        await wait_ha(s)
        async with s.post(f"{HA}/api/onboarding/users", json={
            "client_id": CID, "name": "Test", "username": "test", "password": "test-test-test", "language": "de"}) as r:
            code = (await r.json())["auth_code"]
        async with s.post(f"{HA}/auth/token", data={
            "grant_type": "authorization_code", "code": code, "client_id": CID}) as r:
            token = (await r.json())["access_token"]
        hdr = {"Authorization": f"Bearer {token}"}

        async with s.ws_connect(f"{HA}/api/websocket") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": token})
            await ws.receive_json()
            n = 0

            async def call(msg):
                nonlocal n
                n += 1
                await ws.send_json({"id": n, **msg})
                while True:
                    m = await ws.receive_json()
                    if m.get("id") == n and m["type"] == "result":
                        if not m["success"]:
                            die(f"{msg['type']}: {m['error']}")
                        return m["result"]

            discovery_flow = None
            for _ in range(60):
                flows = [f for f in await call({"type": "config_entries/flow/progress"}) if f["handler"] == "borg_server"]
                if flows:
                    discovery_flow = flows[0]
                    break
                await asyncio.sleep(1)
            if not discovery_flow or discovery_flow.get("step_id") != "hassio_confirm":
                die(f"keine Erkennung: {discovery_flow}")
            async with s.post(f"{HA}/api/config/config_entries/flow/{discovery_flow['flow_id']}", json={}, headers=hdr) as r:
                res = await r.json()
            if res.get("type") != "create_entry":
                die(f"Erkennung bestätigen: {res}")
            entry_id = res["result"]["entry_id"]
            agent = f"borg_server.{entry_id}"
            ok("Erkennung angezeigt und bestätigt, Eintrag angelegt")

            for _ in range(30):
                agents = [a["agent_id"] for a in (await call({"type": "backup/agents/info"}))["agents"]]
                if agent in agents:
                    break
                await asyncio.sleep(1)
            else:
                die(f"Speicherort fehlt: {agents}")
            ok(f"Speicherort in HA: {agent}")
            await wait_until_entry_saved(entry_id)

            if BACKUP_KEY:
                await encrypt_only_for_borg(call, agent)
                ok("Verschlüsselung für Borg an, Schlüssel gesetzt")
            with open("/config/marker.txt", "w") as f:
                f.write("eins")
            job = await call({"type": "backup/generate", "agent_ids": ["backup.local", agent],
                              "name": "E2E", "password": BACKUP_KEY, "include_database": True})
            backup = None
            for _ in range(240):
                info = await call({"type": "backup/info"})
                done = [b for b in info["backups"] if agent in b.get("agents", {})]
                if done:
                    backup = done[0]
                    break
                if info.get("last_action_event", {}).get("state") == "failed":
                    die(f"Backup fehlgeschlagen: {info['last_action_event']}")
                await asyncio.sleep(1)
            if not backup:
                die(f"Backup nicht im Speicherort (Job {job})")
            bid = backup["backup_id"]
            if bool(backup["agents"][agent].get("protected")) != bool(BACKUP_KEY):
                die(f"Backup {'nicht ' if BACKUP_KEY else ''}verschlüsselt")
            ok(f"Backup {bid} in Borg gesichert ({backup['agents'][agent]['size']} Bytes"
               f"{', verschlüsselt übertragen' if BACKUP_KEY else ''})")

            async def fetch(agent_id, path, password=None):
                params = {"agent_id": agent_id, **({"password": password} if password else {})}
                async with s.get(f"{HA}/api/backup/download/{bid}", params=params, headers=hdr) as r:
                    if r.status != 200:
                        die(f"Download {agent_id}: {r.status}")
                    with open(path, "wb") as f:
                        async for chunk in r.content.iter_chunked(1 << 20):
                            f.write(chunk)

            seconds_until_app_imported_backup_into_repo = 15
            await asyncio.sleep(seconds_until_app_imported_backup_into_repo)
            await fetch("backup.local", "/tmp/local.tar")
            if BACKUP_KEY:
                await fetch(agent, "/tmp/borg-encrypted.tar")
                if not inner_archives_encrypted("/tmp/borg-encrypted.tar"):
                    die("Backup aus Borg kommt unverschlüsselt zurück")
                ok("Backup aus Borg kommt wieder verschlüsselt zurück")
            await fetch(agent, "/tmp/borg.tar", BACKUP_KEY)
            if content("/tmp/local.tar") != content("/tmp/borg.tar"):
                die(f"Backup aus Borg weicht inhaltlich vom lokalen ab: {differences('/tmp/local.tar', '/tmp/borg.tar')}")
            ok("Download aus Borg inhaltlich gleich dem lokalen Backup (gleiche Einträge und Dateien"
               f"{', von HA mit dem Schlüssel entschlüsselt' if BACKUP_KEY else ''})")

            with open("/config/marker.txt", "w") as f:
                f.write("zwei")
            json.dump({"bid": bid, "agent": agent}, open("/tmp/e2e.json", "w"))
            await restore_while_ha_drops_connection_to_restart(call, bid, agent)
            ok("Wiederherstellen aus Borg gestartet")


asyncio.run(main())
