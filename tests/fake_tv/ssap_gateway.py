"""Fake LG second-screen (SSAP) gateway, as the bridge sees it on 127.0.0.1.

Behaviour is driven by files in the state directory, like the fake luna-send:
  prompt          accept (default) | deny | ignore   answer to the pairing prompt
  reject_signed   present: refuse the signed manifest (newer firmware)
  silent          present: never answer anything
Records:
  prompts.log         one line per pairing prompt shown
  registrations.log   signed/unsigned, with or without a client key
  buttons.log         one button name per line, as the input socket got them
  media.log           one media.controls action per line
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys

from aiohttp import WSMsgType, web

STATE = Path(sys.argv[2])
PORT = int(sys.argv[1])
MEDIA = Path(sys.argv[3]) if len(sys.argv) > 3 else None  # the fake TV's media state
KEY = "fake-client-key-0123456789"


def flag(name: str, default: str = "") -> str:
    p = STATE / name
    return p.read_text().strip() if p.exists() else default


def log(name: str, line: str) -> None:
    with open(STATE / name, "a") as f:
        f.write(line + "\n")


async def main_ws(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    await ws.ping()  # the bridge must answer pings
    async for msg in ws:
        if msg.type is not WSMsgType.TEXT:
            break
        m = json.loads(msg.data)
        mid, mtype = m.get("id"), m.get("type")
        if (STATE / "silent").exists():
            continue  # a gateway that never answers
        if mtype == "hello":
            # As an LG G3 (webOS 23) answers: no id.
            await ws.send_json({"type": "hello", "payload": {
                "protocolVersion": 1, "deviceType": "tv", "deviceOS": "webOS",
                "deviceOSVersion": "4.1.0", "deviceOSReleaseVersion": "8.3.1",
                "deviceUUID": "0e49a3d3-fe03-3ee7-a2a0-cf22aa2c0a49",
                "pairingTypes": ["PIN", "PROMPT", "COMBINED"]}})
        elif mtype == "register":
            p = m["payload"]
            signed = "signatures" in p["manifest"]
            log("registrations.log", f"{'signed' if signed else 'unsigned'} key={p.get('client-key', '')}")
            if signed and (STATE / "reject_signed").exists():
                await ws.send_json({"id": mid, "type": "error", "error": "500 Application error", "payload": {}})
                continue
            if p.get("client-key") == KEY:
                await ws.send_json({"id": mid, "type": "registered", "payload": {"client-key": KEY}})
                continue
            log("prompts.log", "prompt")
            await ws.send_json({"id": mid, "type": "response", "payload": {"pairingType": "PROMPT"}})
            answer = flag("prompt", "accept")
            if answer == "ignore":
                continue
            await asyncio.sleep(0.5)
            if answer == "deny":
                await ws.send_json({"id": mid, "type": "error", "error": "403 User denied access", "payload": {}})
            else:
                await ws.send_json({"id": mid, "type": "registered", "payload": {"client-key": KEY}})
        elif mtype == "request" and m["uri"].endswith("networkinput/getPointerInputSocket"):
            # Like the real TV: the LAN address, which the bridge must not use.
            path = f"ws://192.0.2.1:{PORT}/resources/0a1b2c/netinput.pointer.sock"
            await ws.send_json({"id": mid, "type": "response", "payload": {"returnValue": True, "socketPath": path}})
        elif mtype == "request" and "/media.controls/" in m["uri"]:
            action = m["uri"].rsplit("/", 1)[1]
            log("media.log", action)
            # Like an app with a media session: play and pause change its state.
            if MEDIA and MEDIA.exists() and action in ("play", "pause", "stop"):
                items = json.loads(MEDIA.read_text())
                new = {"play": "playing", "pause": "paused", "stop": "stopped"}[action]
                MEDIA.write_text(json.dumps([dict(i, playState=new) for i in items]))
            await ws.send_json({"id": mid, "type": "response", "payload": {"returnValue": True}})
        elif mtype == "request":
            await ws.send_json({"id": mid, "type": "response", "payload": {"returnValue": True}})
    return ws


async def input_ws(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    async for msg in ws:
        if msg.type is not WSMsgType.TEXT:
            break
        fields = dict(l.split(":", 1) for l in msg.data.split("\n") if ":" in l)
        if fields.get("type") == "button" and msg.data.endswith("\n\n"):
            log("buttons.log", fields["name"])
    return ws


app = web.Application()
app.router.add_get("/", main_ws)
app.router.add_get("/resources/0a1b2c/netinput.pointer.sock", input_ws)
web.run_app(app, host="127.0.0.1", port=PORT, print=None)
