#!/usr/bin/env python3
"""Says which store apps have a version for ARM computers such as a Raspberry Pi.

Asks Flathub, where the installed apps come from. Website apps run in the
browser, so they are not listed.
"""
import json
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
apps = json.loads((HERE / "system_files/usr/lib/nokaze/nokaze_tv/apps.json").read_text())
wrong = 0
for app in apps:
    if app["kind"] == "web":
        continue
    try:
        with urllib.request.urlopen(f"https://flathub.org/api/v2/summary/{app['flatpak']}", timeout=30) as r:
            arches = json.load(r).get("arches") or []
    except Exception as e:
        print(f"ARM {app['id']}: could not ask ({e})")
        continue
    arm, listed = "aarch64" in arches, "aarch64" in app.get("only", ["aarch64"])
    note = "" if arm == listed else "   <-- the store list says otherwise"
    wrong += arm != listed
    print(f"ARM {app['id']} ({app['flatpak']}): {'yes' if arm else 'no'}, offered for {', '.join(arches) or 'nothing'}{note}")
sys.exit(1 if wrong and "--strict" in sys.argv else 0)
