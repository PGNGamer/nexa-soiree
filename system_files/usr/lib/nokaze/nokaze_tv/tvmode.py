"""TV mode for a service that only has an ordinary website.

Some services have no TV version that a PC may open. For those, an app in the
catalogue can ask for "tv": the site is enlarged so it reads from the couch,
the item the remote is on gets a clear outline, and a video opens full screen.
The site itself is not changed and nothing is blocked.
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

# Chrome keeps one zoom level per site in the profile; a level is a power of 1.2.
STEP = 1.2

# Sites often hide the outline that shows where the remote is. Put one back.
# A sheet added this way is allowed by sites that forbid added <style> tags.
OUTLINE = r"""
(() => {
  if (window.__nokazeTv) return false;
  window.__nokazeTv = true;
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(':focus-visible:not(body):not(video):not(iframe):not(:fullscreen)' +
    '{outline:.22rem solid #fff!important;outline-offset:.18rem!important;' +
    'box-shadow:0 0 0 .5rem rgba(0,0,0,.55)!important}');
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  return true;
})()
"""


def hosts(app: dict) -> list[str]:
    """Every address of this app that may show a page of its own."""
    found = [urlsplit(app["url"]).hostname or ""]
    for domain in app.get("domains", []):
        found += [domain, "www." + domain]
    found += app.get("tv", {}).get("hosts", [])
    return list(dict.fromkeys(h for h in found if h))


def set_zoom(profile: Path, names: list[str], factor: float) -> bool:
    """Save a zoom for these sites in a browser profile that is not in use.
    Leaves the profile alone if its settings can't be read."""
    file = Path(profile) / "Default" / "Preferences"
    try:
        prefs = json.loads(file.read_text()) if file.exists() else {}
    except (OSError, ValueError):
        return False
    if not isinstance(prefs, dict):
        return False
    level = math.log(factor) / math.log(STEP)
    levels = prefs.setdefault("partition", {}).setdefault("per_host_zoom_levels", {}).setdefault("x", {})
    if not isinstance(levels, dict):
        return False
    stamp = str(int((time.time() + 11644473600) * 1_000_000))     # Chrome counts from the year 1601
    changed = False
    for name in names:
        old = levels.get(name)
        if not isinstance(old, dict) or abs(old.get("zoom_level", 0) - level) > 0.001:
            levels[name] = {"last_modified": stamp, "zoom_level": level}
            changed = True
    if changed:
        file.parent.mkdir(parents=True, exist_ok=True)
        new = file.with_name("Preferences.new")
        new.write_text(json.dumps(prefs))
        os.replace(new, file)
    return True


def open_full_screen(app: dict, address: str, playing: bool, done: str | None) -> bool:
    """True when a video has just started on a page that is for watching,
    once for each such page: after Back, it stays out of full screen."""
    part = app.get("tv", {}).get("fullscreen")
    return bool(part and playing and address != done and part in urlsplit(address).path)
