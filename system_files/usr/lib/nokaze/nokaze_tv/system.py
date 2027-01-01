"""Everything that asks the operating system to do something."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import pty
import re
import shutil
from pathlib import Path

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

def is_speaker(info: str) -> bool:
    """A speaker, soundbar or headphones, going by what the device says about itself."""
    return "Icon: audio-" in info or "0000110b-0000-1000-8000-00805f9b34fb" in info.lower()


async def bluetooth_find(seconds: int = 12, speakers: bool = False) -> list[dict]:
    """Controllers and remotes nearby, or speakers when asked for those."""
    await run("bluetoothctl", "power", "on", timeout=8)
    await run("bluetoothctl", "--timeout", str(seconds), "scan", "on", timeout=seconds + 6)
    _, out = await run("bluetoothctl", "devices", timeout=8)
    found = []
    for mac, name in re.findall(r"^Device ((?:[0-9A-F]{2}:){5}[0-9A-F]{2}) (.+)$", out, re.M):
        _, info = await run("bluetoothctl", "info", mac, timeout=8)
        if is_speaker(info) if speakers else is_input(name, info):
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
    return await Pairing(mac).run()


class Pairing:
    """Pairs the way a person does it by hand in bluetoothctl.

    Some TV remotes only call out for three seconds at a time, so the pairing has
    to start the moment the remote is heard. One-off commands miss that moment.
    """
    HEARD = ("[NEW] Device", "RSSI:", "ManufacturerData", "Connected: yes")
    COLORS = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x01\x02\r]")

    def __init__(self, mac: str, seconds: float = 75, pause: float = 4):
        self.mac, self.seconds, self.pause = mac, seconds, pause
        self.asked = -100.0          # when "pair" was last sent
        self.paired = False
        self.known = False           # paired some time ago; does it still answer?
        self.problem = ""

    def read(self, line: str, now: float) -> list[str]:
        """One line of bluetoothctl's output in, the commands to type back out."""
        line = self.COLORS.sub("", line)
        if "AlreadyExists" in line and not self.paired and not self.known:
            self.known = True
            return [f"trust {self.mac}", f"connect {self.mac}"]
        if self.known and "Connection successful" in line:
            self.known, self.paired = False, True
            return []
        if self.known and "Failed to connect" in line:
            # The remote has forgotten this PC (new batteries, or paired with a TV since).
            self.known, self.asked = False, now - self.pause
            return [f"remove {self.mac}"]
        if "Pairing successful" in line or f"{self.mac} Paired: yes" in line:
            first, self.paired = not self.paired, True
            return [f"trust {self.mac}", f"connect {self.mac}"] if first else []
        if "Failed to pair" in line or "not available" in line:
            self.problem = line.strip()
            self.asked = now - self.pause + min(0.5, self.pause / 2)     # try again at the next sign of it
            return []
        if self.mac in line and any(sign in line for sign in self.HEARD) and now - self.asked >= self.pause \
                and not self.paired and not self.known \
                and not line.lstrip().startswith(("pair", "trust", "connect", "remove")):
            self.asked = now
            return [f"pair {self.mac}"]
        return []

    async def run(self) -> bool:
        import pty
        if not shutil.which("bluetoothctl"):
            return False
        loop = asyncio.get_running_loop()
        ours, theirs = pty.openpty()        # a terminal, so each line arrives as it is printed
        lines: asyncio.Queue[str] = asyncio.Queue()
        held = [b""]

        def incoming():
            try:
                held[0] += os.read(ours, 4096)
            except OSError:
                loop.remove_reader(ours)
                return
            *whole, held[0] = held[0].split(b"\n")
            for one in whole:
                lines.put_nowait(one.decode(errors="replace"))

        def type_in(command: str):
            os.write(ours, command.encode() + b"\n")

        proc = await asyncio.create_subprocess_exec(
            "bluetoothctl", stdin=theirs, stdout=theirs, stderr=theirs, start_new_session=True,
            env={**os.environ, "LC_ALL": "C.UTF-8", "TERM": "dumb"})
        os.close(theirs)
        loop.add_reader(ours, incoming)
        try:
            await asyncio.sleep(0.5)
            for command in ("power on", "scan on", f"pair {self.mac}"):
                type_in(command)
            start = self.asked = loop.time()
            done_at = None
            while loop.time() - start < self.seconds and (done_at is None or loop.time() < done_at):
                try:
                    line = await asyncio.wait_for(lines.get(), 1)
                except asyncio.TimeoutError:
                    continue
                plain = self.COLORS.sub("", line).strip()
                if self.mac in plain or any(w in plain for w in ("pair", "Pair", "onnect", "Failed", "gent")):
                    log.info("bt: %s", plain[-150:])        # kept in the log, to work out a failed pairing
                for command in self.read(line, loop.time()):
                    log.info("bt: typed %s", command)
                    type_in(command)
                if self.paired and done_at is None:
                    done_at = loop.time() + 6       # time for trust and connect to go through
            for command in ("scan off", "quit"):
                type_in(command)
            await asyncio.sleep(0.3)
        except OSError:
            pass
        finally:
            loop.remove_reader(ours)
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            os.close(ours)
        # Believe the Bluetooth system's own record, not the messages along the way
        _, info = await run("bluetoothctl", "info", self.mac, timeout=8)
        state = " ".join(re.findall(r"(?:Paired|Bonded|Connected): \w+", info))
        log.info("bt: %s ended as: %s. Last problem: %s", self.mac, state or "unknown", self.problem or "none")
        return self.paired and "Paired: yes" in info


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


async def app_running(app_id: str) -> bool:
    """Whether any program of this app is still going."""
    code, out = await run("flatpak", "ps", "--columns=application", timeout=8)
    return code == 0 and app_id in out.split()


def last_lines(file, count: int = 14, width: int = 200) -> list[str]:
    """The end of an app's own messages, tidied up for the screen."""
    try:
        text = Path(file).read_bytes()[-20000:].decode(errors="replace")
    except OSError:
        return []
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
    lines = [" ".join(l.split())[:width] for l in text.splitlines()]
    return [l for l in lines if l][-count:]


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
