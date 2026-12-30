"""Everything that asks the operating system to do something."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import pty
import re
import shutil

import aiohttp

log = logging.getLogger("nokaze.system")
HELPER = os.environ.get("NOKAZE_HELPER", "sudo -n /usr/libexec/nokaze/nokaze-system").split()


async def run(*cmd: str, timeout: float = 30, stdin: str | None = None) -> tuple[int, str]:
    """Run a program and return its exit code and output."""
    if not shutil.which(cmd[0]):
        return 127, f"{cmd[0]} is not installed"
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, "LC_ALL": "C.UTF-8"})
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin.encode() if stdin is not None else None), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "Took too long"
    return proc.returncode, out.decode(errors="replace").strip()


async def helper(verb: str, timeout: float = 60) -> tuple[int, str]:
    return await run(*HELPER, verb, timeout=timeout)


# Network -------------------------------------------------------------------

def split_nmcli(line: str) -> list[str]:
    """nmcli -t separates with ':' and writes real colons as '\\:'."""
    return [re.sub(r"\\(.)", r"\1", p) for p in re.split(r"(?<!\\):", line)]


async def network() -> dict:
    code, out = await run("nmcli", "-t", "-f", "TYPE,STATE,CONNECTION", "device", timeout=8)
    if code:
        return {"online": False, "kind": None, "name": None, "wifi": False}
    rows = [split_nmcli(l) for l in out.splitlines() if l.count(":") >= 2]
    wifi = any(r[0] == "wifi" and r[1] != "unmanaged" for r in rows)
    for kind in ("ethernet", "wifi"):
        for r in rows:
            if r[0] == kind and r[1] == "connected":
                return {"online": True, "kind": kind, "name": r[2], "wifi": wifi}
    return {"online": False, "kind": None, "name": None, "wifi": wifi}


async def wifi_list() -> list[dict]:
    _, out = await run("nmcli", "-t", "-f", "IN-USE,SIGNAL,SECURITY,SSID", "device", "wifi",
                       "list", "--rescan", "yes", timeout=25)
    best: dict[str, dict] = {}
    for line in out.splitlines():
        parts = split_nmcli(line)
        if len(parts) < 4 or not parts[3] or not parts[1].isdigit():
            continue
        item = {"ssid": parts[3], "signal": int(parts[1]), "secure": parts[2] not in ("", "--"),
                "active": parts[0] == "*"}
        old = best.get(item["ssid"])
        if not old or item["active"] or (item["signal"] > old["signal"] and not old["active"]):
            best[item["ssid"]] = item
    return sorted(best.values(), key=lambda w: (not w["active"], -w["signal"]))


async def wifi_join(ssid: str, password: str | None) -> str | None:
    """Returns None on success, or what went wrong."""
    # --ask reads the password from stdin, which keeps it off the command line.
    cmd = ["nmcli", "--ask", "device", "wifi", "connect", ssid] if password else \
        ["nmcli", "device", "wifi", "connect", ssid]
    code, out = await run(*cmd, timeout=60, stdin=(password + "\n") if password else None)
    if code == 0:
        return None
    if "ecret" in out or "assword" in out or "802-11-wireless-security" in out:
        return "That password didn't work. Check it and try again."
    log.info("Wi-Fi join failed: %s", out)
    return f"Couldn't join {ssid}. Move closer to the router or try again."


# Bluetooth controllers -----------------------------------------------------

async def bluetooth_find(seconds: int = 12) -> list[dict]:
    await run("bluetoothctl", "power", "on", timeout=8)
    await run("bluetoothctl", "--timeout", str(seconds), "scan", "on", timeout=seconds + 6)
    _, out = await run("bluetoothctl", "devices", timeout=8)
    found = []
    for mac, name in re.findall(r"^Device ((?:[0-9A-F]{2}:){5}[0-9A-F]{2}) (.+)$", out, re.M):
        _, info = await run("bluetoothctl", "info", mac, timeout=8)
        if is_input(name, info):
            found.append({"mac": mac, "name": name, "paired": "Paired: yes" in info,
                          "connected": "Connected: yes" in info})
    return found


def is_input(name: str, info: str) -> bool:
    """A controller, keyboard or TV remote, going by what the device says about itself."""
    from .controls import REMOTE_NAME
    return ("Icon: input-" in info or "00001812-0000-1000-8000-00805f9b34fb" in info.lower()
            or "Appearance: 0x0180" in info or bool(REMOTE_NAME.search(name)))


async def bluetooth_pair(mac: str) -> bool:
    if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
        return False
    # Some TV remotes only call out for three seconds at a time, and Bluetooth forgets
    # a silent device after half a minute. So keep listening, and try more than once.
    listening = asyncio.create_task(run("bluetoothctl", "--timeout", "60", "scan", "on", timeout=66))
    try:
        for attempt in range(4):
            await run("bluetoothctl", "--agent", "NoInputNoOutput", "--timeout", "12", "pair", mac, timeout=16)
            _, info = await run("bluetoothctl", "info", mac, timeout=8)
            if "Paired: yes" in info or "Bonded: yes" in info:
                break
            await asyncio.sleep(1)
        await run("bluetoothctl", "trust", mac, timeout=8)
        if "Connected: yes" not in info:
            await run("bluetoothctl", "--timeout", "12", "connect", mac, timeout=16)
            _, info = await run("bluetoothctl", "info", mac, timeout=8)
        return "Connected: yes" in info or "Paired: yes" in info
    finally:
        listening.cancel()


# Apps ----------------------------------------------------------------------

def read_progress(text: str) -> float | None:
    """Turn flatpak's 'Installing 2/5… 40%' into one number from 0 to 1."""
    steps = re.findall(r"(\d+)/(\d+)", text)
    percents = re.findall(r"(\d{1,3})%", text)
    if not percents:
        return None
    part = min(100, int(percents[-1])) / 100
    if steps:
        i, n = int(steps[-1][0]), int(steps[-1][1])
        if n and i <= n:
            return min(1.0, (i - 1 + part) / n)
    return part


async def installed_apps() -> set[str]:
    code, out = await run("flatpak", "list", "--app", "--columns=application", timeout=20)
    return set(out.split()) if code == 0 else set()


def read_hits(body: dict) -> list[dict]:
    """Keep what the store needs from a Flathub search reply."""
    out = []
    for h in body.get("hits", []):
        if h.get("type") not in ("desktop-application", "desktop", None) or not re.fullmatch(r"[A-Za-z0-9_.-]+", h["app_id"]):
            continue
        cats = h.get("main_categories") or []
        cats = [cats] if isinstance(cats, str) else cats
        out.append({"flatpak": h["app_id"], "name": str(h["name"])[:40], "about": str(h.get("summary") or "")[:120],
                    "verified": bool(h.get("verification_verified")), "game": any(c.lower() == "game" for c in cats)})
    return out


async def search_flathub(text: str) -> list[dict]:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), trust_env=True) as s:
        async with s.post("https://flathub.org/api/v2/search", json={"query": text, "hits_per_page": 24}) as r:
            r.raise_for_status()
            return read_hits(await r.json())


async def install_app(app_id: str, on_progress) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", app_id):
        return False
    await run("flatpak", "remote-add", "--user", "--if-not-exists", "flathub",
              "https://dl.flathub.org/repo/flathub.flatpakrepo", timeout=60)
    if not shutil.which("flatpak"):
        return False
    # flatpak only reports progress to a terminal, so give it one.
    master, slave = pty.openpty()
    proc = await asyncio.create_subprocess_exec(
        "flatpak", "install", "--user", "-y", "flathub", app_id,
        stdin=asyncio.subprocess.DEVNULL, stdout=slave, stderr=slave,
        env={**os.environ, "LC_ALL": "C.UTF-8", "TERM": "xterm", "COLUMNS": "120"})
    os.close(slave)
    os.set_blocking(master, False)
    tail, highest = "", 0.0
    try:
        while True:
            try:
                chunk = os.read(master, 65536).decode(errors="replace")
                tail = (tail + chunk)[-600:]
                now = read_progress(tail)
                if now is not None and now > highest:
                    highest = now
                    on_progress(highest)
            except BlockingIOError:
                pass
            except OSError:
                break
            if proc.returncode is not None:
                break
            await asyncio.sleep(0.25)
        await proc.wait()
    finally:
        os.close(master)
        if proc.returncode is None:
            proc.kill()
    if proc.returncode:
        log.warning("Installing %s failed: %s", app_id, re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", tail)[-300:])
    return proc.returncode == 0


async def remove_app(app_id: str) -> bool:
    return (await run("flatpak", "uninstall", "--user", "-y", "--noninteractive", app_id, timeout=120))[0] == 0


# Updates -------------------------------------------------------------------

def read_bootc(text: str) -> dict:
    """The few facts about OS versions that the screen shows."""
    try:
        status = json.loads(text)["status"]
    except (ValueError, KeyError, TypeError):
        return {"supported": False}

    def brief(entry):
        image = (entry or {}).get("image") or {}
        if not image:
            return None
        return {"version": image.get("version"), "date": (image.get("timestamp") or "")[:10],
                "digest": image.get("imageDigest")}
    return {"supported": bool(brief(status.get("booted"))), "current": brief(status.get("booted")),
            "waiting": brief(status.get("staged")), "previous": brief(status.get("rollback"))}


async def os_status() -> dict:
    code, out = await helper("status")
    return read_bootc(out) if code == 0 else {"supported": False}
