"""Läuft im HA-Container: Onboarding, Erkennung bestätigen, Backup in Borg, Download, Löschen."""

import asyncio
import hashlib
import sys

import aiohttp

HA = "http://127.0.0.1:8123"
CID = "http://127.0.0.1:8123/"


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


async def after_restart(s):
    """Nach einem Neustart: Anmelden, Speicherort muss wieder da sein."""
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
        token = (await r.json())["access_token"]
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


async def main():
    async with aiohttp.ClientSession() as s:
        if RESTART:
            await wait_ha(s)
            return await after_restart(s)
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

            # Erkennung: Flow wartet auf Bestätigung
            flow = None
            for _ in range(60):
                flows = [f for f in await call({"type": "config_entries/flow/progress"}) if f["handler"] == "borg_server"]
                if flows:
                    flow = flows[0]
                    break
                await asyncio.sleep(1)
            if not flow or flow.get("step_id") != "hassio_confirm":
                die(f"keine Erkennung: {flow}")
            async with s.post(f"{HA}/api/config/config_entries/flow/{flow['flow_id']}", json={}, headers=hdr) as r:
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

            async def digest(agent_id):
                h = hashlib.sha256()
                async with s.get(f"{HA}/api/backup/download/{bid}", params={"agent_id": agent_id}, headers=hdr) as r:
                    if r.status != 200:
                        die(f"Download {agent_id}: {r.status}")
                    async for chunk in r.content.iter_chunked(1 << 20):
                        h.update(chunk)
                return h.hexdigest()

            if await digest(agent) != await digest("backup.local"):
                die("Backup aus Borg weicht vom lokalen ab")
            ok("Download aus Borg bitgenau gleich dem lokalen Backup")

            await call({"type": "backup/delete", "backup_id": bid})
            info = await call({"type": "backup/info"})
            if any(b["backup_id"] == bid for b in info["backups"]):
                die("nach dem Löschen noch da")
            errs = info.get("agent_errors") or {}
            if errs:
                die(f"Fehler der Speicherorte: {errs}")
            ok("Löschen über HA entfernt das Archiv")


asyncio.run(main())
