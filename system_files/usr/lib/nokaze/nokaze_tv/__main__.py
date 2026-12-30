"""Starts Nokaze TV. Normally run by the nokaze-core user service."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
from pathlib import Path

from .core import Core
from .server import serve

TV_PORT = int(os.environ.get("NOKAZE_TV_PORT", "7410"))
PHONE_PORT = int(os.environ.get("NOKAZE_PHONE_PORT", "7411"))
DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "nokaze"
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "nokaze"


def platform() -> dict:
    """What differs between builds, such as the PC image and the Raspberry Pi
    image: which browser there is and whether it came with the system. A build
    that needs nothing different has no file."""
    try:
        found = json.loads(Path(os.environ.get("NOKAZE_PLATFORM", "/etc/nokaze/platform.json")).read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


PLATFORM = platform()


def shell_command(key: str) -> list[str]:
    browser = os.environ.get("NOKAZE_SHELL_BROWSER", " ".join(PLATFORM.get("shell_browser", ["chromium-browser"]))).split()
    return browser + [
        f"--app=http://127.0.0.1:{TV_PORT}/?k={key}", f"--user-data-dir={DATA / 'home-screen'}",
        "--ozone-platform=wayland", "--kiosk", "--no-first-run", "--no-default-browser-check",
        "--hide-crash-restore-bubble", "--password-store=basic", "--disable-pinch", "--ignore-gpu-blocklist",
        "--overscroll-history-navigation=0", "--disable-features=Translate",
    ]


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    DATA.mkdir(parents=True, exist_ok=True)
    core = Core(DATA, CACHE, {"shell_command": shell_command, **{k: PLATFORM[k] for k in ("web_command", "web_data", "built_in") if k in PLATFORM}})
    runners = await serve(core, TV_PORT, PHONE_PORT)
    await core.run_loops()
    done = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, done.set)
    await done.wait()
    await core.stop()
    for runner in runners:
        await runner.cleanup()


asyncio.run(main())
