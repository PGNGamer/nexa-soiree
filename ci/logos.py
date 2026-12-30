#!/usr/bin/env python3
"""Fetches catalogue logos the way a Soirée PC does and shows what came back.

    python3 ci/logos.py OUT_FOLDER [app ids...]      (no ids: the whole catalogue)
    python3 ci/logos.py OUT_FOLDER https://a.example/ https://b.example/

With addresses instead of ids it tries each page as a logo page, to help choose one.

Prints one line per app and saves sheet.png: each logo on a home-screen tile.
"""
import asyncio
import json
import logging
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "system_files/usr/lib/nokaze"))
from nokaze_tv import icons  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

TILE, GAP = 172, 44


async def look(box, pages) -> None:
    """Says what each page answers and which icons it lists."""
    import aiohttp
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140 Safari/537.36",
               "Accept-Language": "en"}
    async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=25),
                                     max_line_size=32768, max_field_size=32768) as s:
        for page in pages:
            try:
                async with s.get(page) as r:
                    text = (await r.content.read(600_000)).decode(errors="replace")
                    links = icons.Links()
                    links.feed(text)
                    print(f"LOOK {page}: answer {r.status}, ended at {r.url}, manifest {links.manifest}, icons {sorted(links.icons, reverse=True)[:6]}")
            except Exception as e:
                print(f"LOOK {page}: {e!r}")


def main() -> int:
    out, wanted = Path(sys.argv[1]), set(sys.argv[2:])
    apps = json.loads((HERE / "system_files/usr/lib/nokaze/nokaze_tv/apps.json").read_text())
    apps = [a for a in apps if not wanted or a["id"] in wanted]
    pages = sorted(w for w in wanted if "://" in w)
    if pages:       # try these pages out as logo pages
        apps = [{"id": f"page{n}", "name": page, "url": page} for n, page in enumerate(pages, 1)]
        for a in apps:
            print(f"LOGO {a['id']} is {a['name']}")
        logging.basicConfig(level=logging.INFO)
        asyncio.run(look(box, pages))
    (out / "logos").mkdir(parents=True, exist_ok=True)
    box = icons.Icons(out / "logos", [])
    asyncio.run(box.update(apps))
    sheet = Image.new("RGB", (GAP + len(apps) * (TILE + GAP), TILE + 2 * GAP + 20), "#0c0c10")
    pen, missing = ImageDraw.Draw(sheet), 0
    for n, app in enumerate(apps):
        x, file = GAP + n * (TILE + GAP), out / "logos" / f"{app['id']}.png"
        pen.text((x, GAP + TILE + 8), app["id"], fill="#bbb")
        if not file.exists():
            missing += 1
            print(f"LOGO {app['id']}: none")
            continue
        meta, logo = json.loads(file.with_suffix(".json").read_text()), Image.open(file).convert("RGBA")
        where = "the package or its own site"
        if meta.get("from"):        # this app names a logo page
            where = "the package, because its logo page gave nothing" if time.time() - meta["at"] > 86400 else meta["from"]
        print(f"LOGO {app['id']}: {logo.width}x{logo.height}, fills the tile: {meta['fills']}, from {where}")
        size = TILE if meta["fills"] else int(TILE * 0.66)
        if not meta["fills"]:
            pen.rounded_rectangle((x, GAP, x + TILE, GAP + TILE), 38, fill="#2f2f36")
        logo.thumbnail((size, size), Image.LANCZOS)
        sheet.paste(logo, (x + (TILE - logo.width) // 2, GAP + (TILE - logo.height) // 2), logo)
    sheet.save(out / "sheet.png")
    return 1 if missing and wanted and not pages else 0


if __name__ == "__main__":
    sys.exit(main())
