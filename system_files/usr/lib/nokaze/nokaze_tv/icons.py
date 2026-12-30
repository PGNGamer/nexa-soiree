"""App logos, taken from each app's own package or website. None are bundled.

An app in the catalogue can name a "logo" page. That is for a service whose
package carries a different picture, such as a YouTube player with its own icon:
the logo then comes from the service's website, and the package is the fallback.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import aiohttp
from PIL import Image

log = logging.getLogger("nokaze.icons")
FLATHUB = "https://flathub.org/api/v2/appstream/"
MAX = 4 * 2**20
KEEP_DAYS = 30
SIZES = ["512x512", "256x256", "192x192", "128x128"]


class Links(HTMLParser):
    """Collects the icons a web page says it has."""

    def __init__(self):
        super().__init__()
        self.icons: list[tuple[int, str]] = []
        self.manifest: str | None = None

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        rel = a.get("rel", "").lower().split()
        if tag != "link" or not a.get("href"):
            return
        if "manifest" in rel:
            self.manifest = a["href"]
        elif any(r in ("icon", "apple-touch-icon", "apple-touch-icon-precomposed") for r in rel):
            default = 180 if "icon" not in rel else 32
            self.icons.append((biggest(a.get("sizes"), default), a["href"]))


def biggest(sizes: str | None, default: int) -> int:
    found = [int(n) for n in re.findall(r"(\d+)x\d+", sizes or "")]
    return max(found, default=default)


def tidy(raw: bytes) -> tuple[bytes, bool] | None:
    """Returns a clean PNG and whether the art fills its whole square."""
    img = Image.open(io.BytesIO(raw))
    if img.format == "ICO":
        img.size = max(img.info.get("sizes", {img.size}))
    if max(img.size) > 4096:
        return None
    img = img.convert("RGBA")
    box = img.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    if not box or min(img.size) < 32:
        return None
    img = img.crop(box)
    w, h = img.size
    alpha = img.getchannel("A")
    # Solid edges halfway along each side mean a full square or rounded square.
    edges = [(w // 2, 1), (w // 2, h - 2), (1, h // 2), (w - 2, h // 2),
             (w // 6, 1), (w - w // 6 - 1, 1), (w // 6, h - 2), (w - w // 6 - 1, h - 2)]
    fills = 0.9 < w / h < 1.1 and all(alpha.getpixel(p) > 200 for p in edges)
    img.thumbnail((512, 512), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue(), fills


class Icons:
    def __init__(self, folder: Path, flatpak_dirs: list[Path] | None = None, allow_http: bool = False):
        self.folder = Path(folder)
        self.flatpak_dirs = flatpak_dirs or [Path.home() / ".local/share/flatpak/exports/share/icons/hicolor"]
        self.busy: set[str] = set()
        self.schemes = ("https", "http") if allow_http else ("https",)

    def view(self, app_id: str) -> dict | None:
        try:
            meta = json.loads((self.folder / f"{app_id}.json").read_text())
            return {"src": f"/icons/{app_id}.png?{int(meta['at'])}", "fills": meta["fills"]}
        except (OSError, ValueError, KeyError):
            return None

    def fresh(self, app: dict) -> bool:
        try:
            meta = json.loads((self.folder / f"{app['id']}.json").read_text())
            at = meta["at"]
        except (OSError, ValueError, KeyError):
            return False
        if meta.get("from", "") != app.get("logo"):
            return False                    # saved by an older version, or before this app had a logo page
        return time.time() - at < KEEP_DAYS * 86400

    def save(self, app_id: str, raw: bytes, origin: str | None = None, soon: bool = False) -> bool:
        """origin is the logo page this was meant to come from. soon means it
        came from somewhere else instead, so look again tomorrow."""
        ready = tidy(raw)
        if not ready:
            return False
        at = time.time() - ((KEEP_DAYS - 1) * 86400 if soon else 0)
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / f"{app_id}.png").write_bytes(ready[0])
        (self.folder / f"{app_id}.json").write_text(json.dumps({"fills": ready[1], "at": at, "from": origin}))
        return True

    def installed(self, flatpak: str) -> bytes | None:
        for folder in self.flatpak_dirs:
            for size in SIZES:
                file = folder / size / "apps" / f"{flatpak}.png"
                if file.exists():
                    return file.read_bytes()
        return None

    async def update(self, apps: list[dict], on_new=None) -> int:
        """Fetch logos that are missing or a month old. Returns how many changed."""
        todo = [a for a in apps if not self.fresh(a) and a["id"] not in self.busy]
        if not todo:
            return 0
        self.busy |= {a["id"] for a in todo}
        try:
            return await self._update(todo, on_new)
        finally:
            self.busy -= {a["id"] for a in todo}

    async def _update(self, todo, on_new) -> int:
        done, gate = 0, asyncio.Semaphore(6)
        headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140 Safari/537.36",
                   "Accept-Language": "en"}
        timeout = aiohttp.ClientTimeout(total=25)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout, trust_env=True,
                                         max_line_size=32768, max_field_size=32768) as s:
            async def fetch(app):
                nonlocal done
                async with gate:
                    try:
                        if await self.one(s, app):
                            done += 1
                            if on_new:
                                await on_new()
                    except Exception as e:       # any odd website, never worth stopping for
                        log.info("No logo for %s: %r", app["name"], e)
            await asyncio.gather(*(fetch(app) for app in todo))
        return done

    async def one(self, s, app: dict) -> bool:
        logo = app.get("logo")
        if logo and await self.from_site(s, app["id"], logo, origin=logo):
            return True
        if app.get("flatpak"):
            raw = self.installed(app["flatpak"])
            if not raw:
                info = json.loads(await self.get(s, FLATHUB + app["flatpak"]))
                raw = await self.get(s, info["icon"])
            return await asyncio.to_thread(self.save, app["id"], raw, logo, bool(logo))
        return await self.from_site(s, app["id"], app["url"])

    async def from_site(self, s, app_id: str, address: str, origin: str | None = None) -> bool:
        parts = urlsplit(address)
        root = f"{parts.scheme}://{parts.netloc}/"
        found: list[tuple[int, str]] = []
        for page in dict.fromkeys((root, address)):
            try:
                text = (await self.get(s, page)).decode(errors="replace")
            except (aiohttp.ClientError, ValueError, asyncio.TimeoutError):
                continue
            links = Links()
            links.feed(text[:600_000])
            found += [(size, urljoin(page, href)) for size, href in links.icons]
            if links.manifest:
                try:
                    where = urljoin(page, links.manifest)
                    for icon in json.loads(await self.get(s, where)).get("icons", []):
                        if "maskable" not in icon.get("purpose", "any").split() or "any" in icon.get("purpose", "any"):
                            found.append((biggest(icon.get("sizes"), 32), urljoin(where, icon["src"])))
                except (aiohttp.ClientError, ValueError, KeyError, AttributeError, asyncio.TimeoutError):
                    pass
            if found:
                break
        found += [(100, root + "apple-touch-icon.png"), (16, root + "favicon.ico")]
        for _, url in sorted(found, key=lambda f: -min(f[0], 512)):
            if url.split("?")[0].endswith(".svg"):
                continue
            try:
                if await asyncio.to_thread(self.save, app_id, await self.get(s, url), origin):
                    return True
            except (aiohttp.ClientError, OSError, ValueError, asyncio.TimeoutError):
                continue
        return False

    async def get(self, s, url: str) -> bytes:
        if urlsplit(url).scheme not in self.schemes:
            raise ValueError("not a secure address")
        async with s.get(url) as r:
            r.raise_for_status()
            data = bytearray()
            async for chunk in r.content.iter_chunked(2**16):
                data += chunk
                if len(data) > MAX:
                    raise ValueError("too big")
            return bytes(data)

    def forget(self, app_id: str) -> None:
        for end in ("png", "json"):
            (self.folder / f"{app_id}.{end}").unlink(missing_ok=True)
