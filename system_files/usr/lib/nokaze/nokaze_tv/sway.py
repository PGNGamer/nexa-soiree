"""Small client for Sway, the window manager that puts apps on the screen."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import struct

log = logging.getLogger("nokaze.sway")
MAGIC = b"i3-ipc"
RUN, SUBSCRIBE, OUTPUTS, TREE = 0, 2, 3, 4


class Sway:
    def __init__(self, path: str | None = None):
        self.path = path or os.environ.get("SWAYSOCK", "")
        self._lock = asyncio.Lock()
        self._conn = None

    @staticmethod
    async def _send(writer, kind: int, payload: str) -> None:
        body = payload.encode()
        writer.write(MAGIC + struct.pack("=II", len(body), kind) + body)
        await writer.drain()

    @staticmethod
    async def _recv(reader):
        head = await reader.readexactly(14)
        length, kind = struct.unpack("=II", head[6:])
        return kind, json.loads(await reader.readexactly(length))

    async def _ask(self, kind: int, payload: str = ""):
        async with self._lock:
            for attempt in (1, 2):
                try:
                    if self._conn is None:
                        self._conn = await asyncio.open_unix_connection(self.path)
                    reader, writer = self._conn
                    await self._send(writer, kind, payload)
                    return (await asyncio.wait_for(self._recv(reader), 5))[1]
                except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
                    self._conn = None
                    if attempt == 2:
                        raise

    async def run(self, command: str) -> bool:
        try:
            replies = await self._ask(RUN, command)
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError) as e:
            log.warning("sway did not answer %r: %s", command, e)
            return False
        ok = all(r.get("success") for r in replies)
        if not ok:
            log.info("sway: %s -> %s", command, [r.get("error") for r in replies if not r.get("success")])
        return ok

    async def outputs(self) -> list[dict]:
        return await self._ask(OUTPUTS)

    async def screen(self) -> dict | None:
        """The screen in use, or None if everything is unplugged."""
        active = [o for o in await self.outputs() if o.get("active")]
        return next((o for o in active if o.get("focused")), active[0] if active else None)

    async def windows(self) -> list[dict]:
        found = []

        def walk(node, workspace=None):
            if node["type"] == "workspace":
                workspace = node["name"]
            if node.get("pid") and not node.get("nodes"):
                found.append({"id": node["id"], "pid": node["pid"], "workspace": workspace,
                              "title": node.get("name"), "app_id": node.get("app_id"),
                              "focused": node.get("focused"), "fullscreen": node.get("fullscreen_mode")})
            for child in node.get("nodes", []) + node.get("floating_nodes", []):
                walk(child, workspace)

        walk(await self._ask(TREE))
        return found

    async def set_mode(self, output: str, mode: dict) -> bool:
        return await self.run(
            f'output "{output}" mode {mode["width"]}x{mode["height"]}@{mode["refresh"] / 1000:.3f}Hz')

    async def events(self, *names: str):
        """Yield window and screen events for as long as Sway runs."""
        reader, writer = await asyncio.open_unix_connection(self.path)
        try:
            await self._send(writer, SUBSCRIBE, json.dumps(names))
            await self._recv(reader)
            while True:
                kind, event = await self._recv(reader)
                yield kind & 0x7FFFFFFF, event
        finally:
            writer.close()
