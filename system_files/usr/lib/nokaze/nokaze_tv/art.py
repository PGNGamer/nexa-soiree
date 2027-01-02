"""Artwork for the home screen and screensaver.

Paintings come from The Met's Open Access collection (public domain, free, no
account). A few built-in pictures cover the time before the first download.
"""
from __future__ import annotations

import asyncio
import colorsys
import io
import json
import logging
import random
import time
from pathlib import Path

import aiohttp
from PIL import Image

log = logging.getLogger("nokaze.art")

API = "https://collectionapi.metmuseum.org/public/collection"
COLLECTIONS = {
    "european": ("European paintings", [11]),
    "american": ("American art", [1]),
    "asian": ("Asian art", [6]),
    "modern": ("Modern art", [21]),
    "all": ("A mix of everything", [11, 1, 6, 21]),
}
KEEP = 40                       # pictures kept per collection
BATCH = 12                      # pictures fetched per visit
MAX_BYTES = 40 * 2**20
SHAPE = (1.2, 2.3)              # wide pictures only, so they fill a TV
Image.MAX_IMAGE_PIXELS = 200_000_000


def tones(img: Image.Image) -> dict:
    """The painting's dark tone and accent. The interface borrows both."""
    small = img.convert("RGB").resize((48, 27))
    pixels = list(small.get_flattened_data() if hasattr(small, "get_flattened_data") else small.getdata())
    hls = [colorsys.rgb_to_hls(*(c / 255 for c in p)) for p in pixels]
    # Accent: the most colorful area that is neither very dark nor blown out.
    bins: dict[int, list] = {}
    for h, l, s in hls:
        if 0.18 < l < 0.85:
            bins.setdefault(int(h * 12) % 12, []).append((h, s))
    if bins:
        group = max(bins.values(), key=lambda g: sum(s for _, s in g))
        hue = sorted(h for h, _ in group)[len(group) // 2]
        sat = sorted(s for _, s in group)[int(len(group) * 0.8)]
    else:
        hue, sat = 0.1, 0.0
    to_hex = lambda h, l, s: "#%02x%02x%02x" % tuple(round(c * 255) for c in colorsys.hls_to_rgb(h, l, s))
    return {"dark": to_hex(hue, 0.045, min(0.45, sat * 0.6)),
            "accent": to_hex(hue, 0.70, min(0.75, 0.15 + sat * 0.8))}


def prepare(raw: bytes) -> tuple[bytes, dict] | None:
    """Check, shrink and re-save a download. None if it won't suit a TV."""
    img = Image.open(io.BytesIO(raw))
    if img.format not in ("JPEG", "PNG", "WEBP"):
        return None
    w, h = img.size
    if w < 1600 or not SHAPE[0] <= w / h <= SHAPE[1]:
        return None
    img.draft("RGB", (3840, 2160))
    img = img.convert("RGB")
    img.thumbnail((3840, 3840), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=88, progressive=True)
    return out.getvalue(), tones(img)


class Art:
    def __init__(self, folder: Path, builtin: Path, api: str = API):
        self.folder, self.builtin, self.api = Path(folder), Path(builtin), api
        self.collection = "european"
        self.busy = False

    def _read(self, folder: Path, prefix: str) -> list[dict]:
        found = []
        for meta in sorted(folder.glob("*.json")):
            try:
                item = json.loads(meta.read_text())
            except (OSError, ValueError):
                continue
            if meta.with_suffix(".jpg").exists():
                item["src"] = f"{prefix}/{meta.stem}.jpg"
                found.append(item)
        return found

    def listing(self) -> list[dict]:
        items = [i for i in self._read(self.folder, "/art/met")
                 if self.collection == "all" or i.get("collection") == self.collection]
        return items if len(items) >= 3 else items + self._read(self.builtin, "/art/builtin")

    async def refresh(self, force: bool = False) -> int:
        """Download a few new pictures. Returns how many were added."""
        if self.busy:
            return 0
        have = [i for i in self._read(self.folder, "") if i.get("collection") == self.collection
                or self.collection == "all"]
        newest = max((i.get("added", 0) for i in have), default=0)
        if not force and len(have) >= BATCH and time.time() - newest < 7 * 86400:
            return 0
        self.busy = True
        try:
            return await self._fetch()
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, KeyError) as e:
            log.info("No new artwork this time: %r", e)
            return 0
        finally:
            self.busy = False

    async def _fetch(self) -> int:
        self.folder.mkdir(parents=True, exist_ok=True)
        added = 0
        timeout = aiohttp.ClientTimeout(total=60)
        headers = {"User-Agent": "KuraboshiTV/1.0 (home screen artwork)"}
        async with aiohttp.ClientSession(timeout=timeout, headers=headers, trust_env=True) as s:
            ids: list[tuple[int, str]] = []
            wanted = [self.collection] if self.collection != "all" else \
                [c for c in COLLECTIONS if c != "all"]
            for name in wanted:
                for dept in COLLECTIONS[name][1]:
                    params = {"departmentId": dept, "isHighlight": "true", "hasImages": "true",
                              "q": "painting", "limit": 500}
                    async with s.get(f"{self.api}/v1.1/search", params=params) as r:
                        r.raise_for_status()
                        ids += [(i, name) for i in (await r.json()).get("objectIDs") or []]
            random.shuffle(ids)
            tried = 0
            for oid, name in ids:
                if added >= BATCH or tried >= 90:
                    break
                target = self.folder / f"{int(oid)}.jpg"
                if target.exists():
                    continue
                tried += 1
                await asyncio.sleep(0.15)           # stay far below the museum's limit
                try:
                    if await self._one(s, int(oid), name, target):
                        added += 1
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError,
                        Image.DecompressionBombError) as e:
                    log.info("Skipped artwork %s: %r", oid, e)
        self._prune()
        return added

    async def _one(self, s, oid: int, name: str, target: Path) -> bool:
        async with s.get(f"{self.api}/v1/objects/{oid}") as r:
            r.raise_for_status()
            info = await r.json()
        url = info.get("primaryImage") or ""
        if not info.get("isPublicDomain") or not url.startswith(("https://", "http://127.0.0.1")):
            return False
        async with s.get(url) as r:
            r.raise_for_status()
            raw = bytearray()
            async for chunk in r.content.iter_chunked(2**16):
                raw += chunk
                if len(raw) > MAX_BYTES:
                    return False
        ready = await asyncio.to_thread(prepare, bytes(raw))
        if not ready:
            return False
        jpg, colors = ready
        target.write_bytes(jpg)
        target.with_suffix(".json").write_text(json.dumps({
            "title": info.get("title") or "Untitled",
            "artist": info.get("artistDisplayName") or info.get("culture") or "Unknown artist",
            "date": info.get("objectDate") or "",
            "place": "The Met", "collection": name, "added": time.time(), **colors}))
        return True

    def _prune(self) -> None:
        by_collection: dict[str, list] = {}
        for meta in self.folder.glob("*.json"):
            try:
                item = json.loads(meta.read_text())
            except (OSError, ValueError):
                continue
            by_collection.setdefault(item.get("collection", ""), []).append((item.get("added", 0), meta))
        for group in by_collection.values():
            for _, meta in sorted(group, key=lambda g: g[0], reverse=True)[KEEP:]:
                meta.with_suffix(".jpg").unlink(missing_ok=True)
                meta.unlink(missing_ok=True)
