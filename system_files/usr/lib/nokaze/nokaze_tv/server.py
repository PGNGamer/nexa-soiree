"""Two small web servers: one for the TV screen, one for paired phones.

The TV one only listens on this PC and needs a key that changes every start.
The phone one is reachable on the home network but does nothing until a phone
has been paired with the code shown on the TV.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from .core import Core, Refused

log = logging.getLogger("nokaze.server")
WEB = Path(__file__).parent / "web"
PHONE_ACTIONS = {"up", "down", "left", "right", "ok", "back", "home", "menu",
                 "playpause", "rewind", "forward", "volume_up", "volume_down", "mute"}
SECURITY = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                               "connect-src 'self' ws:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache",
}


@web.middleware
async def headers(request, handler):
    try:
        response = await handler(request)
    except web.HTTPException as e:
        e.headers.update(SECURITY)
        raise
    if not response.prepared:
        response.headers.update(SECURITY)
    return response


def page(name: str):
    async def send(request):
        return web.FileResponse(WEB / name / "index.html")
    return send


def make_tv_app(core: Core) -> web.Application:
    async def socket(request):
        if not hmac.compare_digest(request.query.get("k", ""), core.key):
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        core.tv_clients.add(ws)
        core.spawn(core.mark_healthy())
        await ws.send_json({"event": "state", "state": core.state()})

        async def answer(msg):
            reply = {"id": msg.get("id")}
            try:
                reply["result"] = await core.request(str(msg.get("op")), msg.get("a") or {})
            except Refused as e:
                reply["error"] = str(e)
            except (KeyError, TypeError, ValueError) as e:
                log.warning("Bad request %s: %r", msg.get("op"), e)
                reply["error"] = "That didn't work."
            except Exception:
                log.exception("Request %s failed", msg.get("op"))
                reply["error"] = "Something went wrong. Try again."
            if not ws.closed:
                await ws.send_json(reply)
        try:
            async for raw in ws:
                if raw.type == WSMsgType.TEXT:
                    core.spawn(answer(json.loads(raw.data)))
        finally:
            core.tv_clients.discard(ws)
        return ws

    app = web.Application(middlewares=[headers])
    app.router.add_get("/", page("tv"))
    app.router.add_get("/ws", socket)
    core.art.folder.mkdir(parents=True, exist_ok=True)
    app.router.add_static("/art/met", core.art.folder)
    core.icons.folder.mkdir(parents=True, exist_ok=True)
    app.router.add_static("/icons", core.icons.folder)
    app.router.add_static("/art/builtin", core.art.builtin)
    app.router.add_static("/fonts", WEB / "fonts")
    app.router.add_static("/brand", WEB / "brand")
    app.router.add_static("/tv", WEB / "tv")
    return app


def make_phone_app(core: Core) -> web.Application:
    async def pair(request):
        try:
            body = await request.json()
            key = core.pairing.claim(str(body["code"]), str(body.get("name", "")))
        except ValueError as e:
            text = "That didn't work." if isinstance(e, json.JSONDecodeError) else str(e)
            return web.json_response({"error": text}, status=403)
        except (KeyError, TypeError):
            return web.json_response({"error": "That didn't work."}, status=400)
        await core.tell({"event": "paired"})
        await core.push()
        return web.json_response({"key": key})

    async def socket(request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=8192)
        await ws.prepare(request)
        try:
            hello = await ws.receive_json(timeout=6)
            remote = core.pairing.check(hello["key"])
        except (TypeError, ValueError, KeyError, asyncio.TimeoutError):
            remote = None
        if not remote:
            await ws.send_json({"event": "unpaired"})
            await ws.close()
            return ws
        core.phones[ws] = remote
        await ws.send_json({"event": "state", "state": core.phone_state()})
        try:
            async for raw in ws:
                if raw.type != WSMsgType.TEXT:
                    continue
                try:
                    await phone_message(core, ws, json.loads(raw.data))
                except Refused as e:
                    await ws.send_json({"event": "toast", "text": str(e)})
                except (KeyError, TypeError, ValueError):
                    pass
        finally:
            core.phones.pop(ws, None)
        return ws

    app = web.Application(middlewares=[headers], client_max_size=4096)
    app.router.add_get("/", page("remote"))
    app.router.add_post("/pair", pair)
    app.router.add_get("/ws", socket)
    app.router.add_static("/fonts", WEB / "fonts")
    app.router.add_static("/brand", WEB / "brand")
    app.router.add_static("/remote", WEB / "remote")
    return app


async def phone_message(core: Core, ws, msg: dict) -> None:
    from . import system
    kind = msg["t"]
    if kind == "press" and msg["a"] in PHONE_ACTIONS:
        a = msg["a"]
        if a == "mute":
            await system.run("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle", timeout=3)
        elif a.startswith("volume"):
            step = "5%+" if a == "volume_up" else "5%-"
            await system.run("wpctl", "set-volume", "-l", "1", "@DEFAULT_AUDIO_SINK@", step, timeout=3)
        else:
            await core.action(a)
    elif kind == "move":
        limit = lambda v: max(-400, min(400, float(v)))
        await core.pointer(limit(msg["x"]), limit(msg["y"]))
    elif kind == "scroll":
        await core.scroll(max(-5, min(5, int(msg["n"]))))
    elif kind == "tap" and core.front == "app":
        core.last_input = time.monotonic()
        await core.sink.click()
    elif kind == "text":
        await core.type(str(msg["s"])[:500])
    elif kind == "erase":
        if core.front == "home":
            await core.tell({"event": "erase"})
        else:
            await core.sink.key("backspace")
    elif kind == "enter" and core.front == "app":
        await core.sink.key("ok")
    elif kind == "launch":
        await core.touch()
        await core.launch(str(msg["app"]))
        await core.push()


async def serve(core: Core, tv_port: int, phone_port: int, phone_host: str = "0.0.0.0"):
    runners = []
    for app, host, port in ((make_tv_app(core), "127.0.0.1", tv_port),
                            (make_phone_app(core), phone_host, phone_port)):
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
        runners.append(runner)
    return runners
