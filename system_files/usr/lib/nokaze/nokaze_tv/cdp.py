"""Talks to an open web app through Chrome's own control port (this PC only).

Used for six things: reading the video's frame rate, going back a page, typing
text from your phone, keeping a kid's app on its own site, TV mode, and pausing
the video when you go to the home screen.
"""
from __future__ import annotations

import asyncio
import json
import logging

import aiohttp

log = logging.getLogger("nokaze.cdp")

# Counts frames of the largest playing video. Safe to run again and again.
SAMPLER = r"""
(() => {
  const v = [...document.querySelectorAll('video')]
    .filter(x => !x.paused && !x.ended && x.readyState > 2 && x.videoWidth)
    .sort((a, b) => b.videoWidth * b.videoHeight - a.videoWidth * a.videoHeight)[0];
  if (!v) return {playing: false};
  if (!v.requestVideoFrameCallback) return {playing: true, fps: null};
  if (!v.__nokaze) {
    const s = v.__nokaze = {times: [], fps: null};
    const step = (_, m) => {
      const last = s.times[s.times.length - 1];
      if (last !== undefined && (m.mediaTime <= last || m.mediaTime - last > 0.5)) s.times = [];
      s.times.push(m.mediaTime);
      if (s.times.length > 97) s.times.shift();
      if (s.times.length >= 49) {
        const d = s.times.slice(1).map((t, i) => t - s.times[i]);
        const mid = [...d].sort((a, b) => a - b)[Math.floor(d.length / 4)];
        const frames = d.reduce((n, x) => n + Math.max(1, Math.round(x / mid)), 0);
        s.fps = frames / (s.times[s.times.length - 1] - s.times[0]);
      }
      v.requestVideoFrameCallback(step);
    };
    v.requestVideoFrameCallback(step);
  }
  // wide: it fills the page, so it is what's being watched and not a preview.
  // long: two minutes or more, or live. Adverts and previews are shorter.
  return {playing: true, fps: v.__nokaze.fps, rate: v.playbackRate, height: v.videoHeight,
          wide: !!document.fullscreenElement || v.getBoundingClientRect().width >= innerWidth * 0.8,
          long: !(v.duration < 120)};
})()
"""

IN_FULLSCREEN = "!!document.fullscreenElement"

PAUSE = "[...document.querySelectorAll('video, audio')].filter(m => !m.paused).map(m => m.pause()).length"

LEAVE_FULLSCREEN = r"""
(() => { if (document.fullscreenElement) { document.exitFullscreen(); return true } return false })()
"""


class Page:
    def __init__(self, port: int):
        self.port = port

    async def targets(self) -> list[dict]:
        timeout = aiohttp.ClientTimeout(total=3)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(f"http://127.0.0.1:{self.port}/json/list") as r:
                return await r.json(content_type=None)

    async def main(self) -> dict | None:
        pages = [t for t in await self.targets() if t["type"] == "page"
                 and not t["url"].startswith(("devtools:", "chrome-extension:"))]
        return pages[0] if pages else None

    async def call(self, target: dict, *calls: tuple[str, dict]) -> list[dict]:
        """Run some commands on one page and return their results."""
        results = []
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(target["webSocketDebuggerUrl"], max_msg_size=2**24) as ws:
                for i, (method, params) in enumerate(calls, 1):
                    await ws.send_str(json.dumps({"id": i, "method": method, "params": params}))
                    while True:
                        msg = await ws.receive(timeout=4)
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            raise ConnectionError("page closed")
                        reply = json.loads(msg.data)
                        if reply.get("id") == i:
                            results.append(reply.get("result", {}))
                            break
        return results

    async def evaluate(self, target: dict, script: str):
        [res] = await self.call(target, ("Runtime.evaluate",
                                         {"expression": script, "returnByValue": True, "userGesture": True}))
        return res.get("result", {}).get("value")

    async def video(self) -> dict:
        """What is playing, looking inside embedded players too."""
        best = {"playing": False}
        for target in await self.targets():
            if target["type"] not in ("page", "iframe"):
                continue
            try:
                info = await self.evaluate(target, SAMPLER)
            except (aiohttp.ClientError, ConnectionError, asyncio.TimeoutError, KeyError):
                continue
            if info and info.get("playing") and (info.get("height") or 0) >= (best.get("height") or 0):
                best = info
        return best

    async def pause(self) -> int:
        """Pause whatever is playing, in the page and in players inside it."""
        stopped = 0
        for t in await self.targets():
            if t["type"] in ("page", "iframe"):
                try:
                    stopped += await self.evaluate(t, PAUSE) or 0
                except (aiohttp.ClientError, ConnectionError, asyncio.TimeoutError, KeyError):
                    continue
        return stopped

    async def full_screen(self) -> bool:
        """Whether the page, or a player inside it, fills the screen."""
        for t in await self.targets():
            if t["type"] in ("page", "iframe") and await self.evaluate(t, IN_FULLSCREEN):
                return True
        return False

    async def back(self) -> bool:
        """Go back one step. False means there is nothing left to go back to."""
        target = await self.main()
        if not target:
            return False
        for t in await self.targets():
            if t["type"] in ("page", "iframe") and await self.evaluate(t, LEAVE_FULLSCREEN):
                return True
        [history] = await self.call(target, ("Page.getNavigationHistory", {}))
        index = history.get("currentIndex", 0)
        earlier = [e for e in history.get("entries", [])[:index] if e["url"] != "about:blank"]
        if not earlier:
            return False
        await self.call(target, ("Page.navigateToHistoryEntry", {"entryId": earlier[-1]["id"]}))
        return True

    async def type(self, text: str) -> bool:
        target = await self.main()
        if not target:
            return False
        await self.call(target, ("Input.insertText", {"text": text}))
        return True

    async def go(self, url: str) -> None:
        target = await self.main()
        if target:
            await self.call(target, ("Page.navigate", {"url": url}))
