# SPDX-License-Identifier: GPL-3.0-or-later
"""Läuft im HA-Container: Onboarding, Erkennung bestätigen, Backup in Borg, Download, Löschen."""

import asyncio
import hashlib
import io
import json
import sys
import tarfile

import aiohttp

HA = "http://127.0.0.1:8123"
CID = "http://127.0.0.1:8123/"


def content(path):
    """Einträge des Backups und Prüfsummen aller Dateien in den inneren Archiven."""
    out, names = {}, []
    with tarfile.open(path) as t:
        for m in t:
            names.append(m.name)
            data = t.extractfile(m).read() if m.isfile() else b""
            if m.name.endswith((".tar.gz", ".tar")):
                with tarfile.open(fileobj=io.BytesIO(data)) as inner:
                    for im in inner:
                        if im.isfile():
                            out[f"{m.name}:{im.name}"] = hashlib.sha256(inner.extractfile(im).read()).hexdigest()
            else:
                out[m.name] = hashlib.sha256(data).hexdigest()
    return names, out


def ok(msg):
    print(f"OK   {msg}", flush=True)


def die(msg):
    print(f"FAIL {msg}", flush=True)
    sys.exit(1)


RESTART = "--nach-neustart" in sys.argv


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

        seconds_until_location_lists_backup_after_start = 90
        for _ in range(seconds_until_location_lists_backup_after_start):
            info = await call({"type": "backup/info"})
            if any(b["backup_id"] == st["bid"] and st["agent"] in b.get("agents", {}) for b in info["backups"]):
                break
            await asyncio.sleep(1)
        else:
            die("Backup nach dem Wiederherstellen nicht im Speicherort gelistet")
        await call({"type": "backup/delete", "backup_id": st["bid"]})
        info = await call({"type": "backup/info"})
        if any(b["backup_id"] == st["bid"] for b in info["backups"]):
            die("nach dem Löschen noch da")
        if info.get("agent_errors"):
            die(f"Fehler der Speicherorte: {info['agent_errors']}")
        ok("Löschen über HA entfernt das Archiv")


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
                    "restore_database": True, "restore_homeassistant": True})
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

            with open("/config/marker.txt", "w") as f:
                f.write("eins")
            job = await call({"type": "backup/generate", "agent_ids": ["backup.local", agent],
                              "name": "E2E", "password": None, "include_database": True})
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
            if backup["agents"][agent].get("protected"):
                die("Backup verschlüsselt")
            ok(f"Backup {bid} in Borg gesichert ({backup['agents'][agent]['size']} Bytes)")

            async def fetch(agent_id, path):
                async with s.get(f"{HA}/api/backup/download/{bid}", params={"agent_id": agent_id}, headers=hdr) as r:
                    if r.status != 200:
                        die(f"Download {agent_id}: {r.status}")
                    with open(path, "wb") as f:
                        async for chunk in r.content.iter_chunked(1 << 20):
                            f.write(chunk)

            seconds_until_app_imported_backup_into_repo = 15
            await asyncio.sleep(seconds_until_app_imported_backup_into_repo)
            await fetch("backup.local", "/tmp/local.tar")
            await fetch(agent, "/tmp/borg.tar")
            if content("/tmp/local.tar") != content("/tmp/borg.tar"):
                die("Backup aus Borg weicht inhaltlich vom lokalen ab")
            ok("Download aus Borg inhaltlich gleich dem lokalen Backup (gleiche Einträge und Dateien)")

            with open("/config/marker.txt", "w") as f:
                f.write("zwei")
            json.dump({"bid": bid, "agent": agent}, open("/tmp/e2e.json", "w"))
            await restore_while_ha_drops_connection_to_restart(call, bid, agent)
            ok("Wiederherstellen aus Borg gestartet")


asyncio.run(main())
