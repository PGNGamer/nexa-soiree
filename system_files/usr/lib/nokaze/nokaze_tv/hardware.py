"""Reads what this PC and TV are made of, for Developer mode and for HDR."""
from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import time
from pathlib import Path

from . import system

SYS, PROC = Path("/sys"), Path("/proc")


def read(path, default: str = "") -> str:
    try:
        return Path(path).read_text(errors="replace").strip()
    except OSError:
        return default


def number(path) -> int | None:
    try:
        return int(read(path))
    except ValueError:
        return None


def size(n: float | None, base: int = 1024) -> str:
    if n is None:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < base or unit == "TB":
            return f"{n:.0f} {unit}" if n >= 100 or unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= base
    return ""


# The TV's own description of itself -----------------------------------------

FRL = {1: "9 Gbps", 2: "18 Gbps", 3: "24 Gbps", 4: "32 Gbps", 5: "40 Gbps", 6: "48 Gbps"}


def read_edid(data: bytes) -> dict:
    """Picks out what matters from an EDID: name, size, HDR, HDMI 2.1 and sound."""
    out: dict = {"hdr10": False, "hlg": False, "dolby_vision": False, "bt2020": False, "audio": []}
    if len(data) < 128 or data[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return out
    out["year"] = 1990 + data[17]
    if data[21] and data[22]:
        out["cm"] = (data[21], data[22])
    for at in range(54, 126, 18):
        block = data[at:at + 18]
        if block[:3] == b"\0\0\0" and block[3] == 0xFC:
            out["name"] = block[5:].split(b"\n")[0].decode("ascii", "replace").strip()
    formats = {1: "PCM", 2: "Dolby Digital", 7: "DTS", 10: "Dolby Digital Plus", 11: "DTS-HD", 12: "Dolby TrueHD"}
    for start in range(128, len(data) - 127, 128):
        ext = data[start:start + 128]
        if ext[0] != 0x02:
            continue
        i, end = 4, min(ext[2] or 127, 127)
        while i < end:
            tag, length = ext[i] >> 5, ext[i] & 31
            body = ext[i + 1:i + 1 + length]
            i += 1 + length
            if tag == 1:
                for a in range(0, len(body) - 2, 3):
                    name = formats.get(body[a] >> 3 & 15)
                    if name:
                        out["audio"].append(f"{name} {(body[a] & 7) + 1} ch")
            elif len(body) >= 7 and ((tag == 3 and body[:3] == b"\xd8\x5d\xc4") or (tag == 7 and body[0] == 0x79)):
                if body[4]:
                    out["tmds"] = body[4] * 5
                out["frl"] = FRL.get(body[6] >> 4)
            elif tag == 7 and body:
                if body[0] == 6 and len(body) >= 2:             # HDR static metadata
                    out["hdr10"], out["hlg"] = bool(body[1] & 4), bool(body[1] & 8)
                    if len(body) > 3 and body[3]:
                        out["max_nits"] = round(50 * 2 ** (body[3] / 32))
                    if len(body) > 4 and body[4]:
                        out["frame_nits"] = round(50 * 2 ** (body[4] / 32))
                elif body[0] == 5 and len(body) >= 2:           # colorimetry
                    out["bt2020"] = bool(body[1] & 0xE0)
                elif body[0] == 1 and body[1:4] == b"\x46\xd0\x00":
                    out["dolby_vision"] = True
    return out


def tv_edid(output: str, root: Path = SYS) -> dict:
    for card in sorted((root / "class/drm").glob(f"card*-{output}")):
        try:
            return read_edid((card / "edid").read_bytes())
        except OSError:
            continue
    return read_edid(b"")


# Sections for Developer mode ------------------------------------------------

def row(label: str, value) -> dict | None:
    value = str(value).strip() if value not in (None, "") else ""
    return {"label": label, "value": value} if value else None


def section(title: str, *rows) -> dict:
    return {"title": title, "rows": [r for r in rows if r]}


def cpu_info() -> dict:
    text = read(PROC / "cpuinfo")
    first = dict(re.findall(r"^([^\t:]+?)\s*:[ \t]*(.*)$", text.split("\n\n")[0], re.M))
    flags = set(first.get("flags", "").split())
    cores = {tuple(re.findall(r"^(?:physical id|core id)\s*: (\d+)", p, re.M)) for p in text.split("\n\n") if p}
    return {"name": first.get("model name", platform.processor()), "threads": os.cpu_count(),
            "cores": len(cores) or None, "microcode": first.get("microcode"), "flags": flags,
            "family": f"family {first.get('cpu family', '?')}, model {first.get('model', '?')}, stepping {first.get('stepping', '?')}"}


def sensors(root: Path = SYS) -> dict[str, list[tuple[str, float]]]:
    found: dict[str, list] = {}
    for chip in sorted((root / "class/hwmon").glob("hwmon*")):
        name = read(chip / "name")
        for t in sorted(chip.glob("temp*_input")):
            value = number(t)
            if value:
                label = read(str(t).replace("_input", "_label")) or "Temperature"
                found.setdefault(name, []).append((label, value / 1000))
    return found


def degrees(found: dict, *chips: str) -> str:
    return ", ".join(f"{label} {t:.0f} °C" for c in chips for label, t in found.get(c, []))


class Usage:
    """Processor use since the last look."""

    def __init__(self):
        self.last = (0, 0)

    def percent(self) -> int:
        parts = [int(x) for x in read(PROC / "stat").split("\n")[0].split()[1:]] or [0] * 5
        idle, total = parts[3] + parts[4], sum(parts)
        was, self.last = self.last, (idle, total)
        span = total - was[1]
        return round(100 * (1 - (idle - was[0]) / span)) if span > 0 else 0


def meminfo() -> dict[str, int]:
    return {k: int(v) * 1024 for k, v in re.findall(r"^(\w+):\s+(\d+) kB", read(PROC / "meminfo"), re.M)}


def read_dimms(text: str) -> list[str]:
    """Memory sticks from dmidecode. Serial numbers are never read."""
    out = []
    for block in text.split("Memory Device")[1:]:
        f = dict(re.findall(r"^\s*([^:\n]+): (.*)$", block, re.M))
        if not f.get("Size") or "No Module" in f["Size"]:
            continue
        speed = f.get("Configured Memory Speed", f.get("Speed", ""))
        bits = [f["Size"], f.get("Type", ""), speed, f.get("Manufacturer", ""), f.get("Part Number", "").strip()]
        out.append(f"{f.get('Locator', 'Slot')}: " + ", ".join(b for b in bits if b and b != "Unknown"))
    return out


def read_vainfo(text: str) -> str:
    """Which video types the graphics chip decodes by itself."""
    names = {"H264": "H.264", "HEVCMain10": "HEVC 10-bit", "HEVCMain": "HEVC", "VP9Profile2": "VP9 10-bit",
             "VP9Profile0": "VP9", "AV1": "AV1", "MPEG2": "MPEG-2", "VC1": "VC-1", "JPEG": "JPEG"}
    found = []
    for profile, entry in re.findall(r"VAProfile(\w+)\s*:\s*(VAEntrypoint\w+)", text):
        if entry != "VAEntrypointVLD":
            continue
        name = next((v for k, v in names.items() if profile.startswith(k)), None)
        if name and name not in found:
            found.append(name)
    return ", ".join(found)


def graphics_cards(root: Path = SYS) -> list[dict]:
    out = []
    for card in sorted((root / "class/drm").glob("card[0-9]")):
        dev = card / "device"
        clock = re.search(r"(\d+)Mhz \*", read(dev / "pp_dpm_sclk"))
        try:
            driver, slot = (dev / "driver").resolve().name, dev.resolve().name
        except OSError:
            driver, slot = "", ""
        out.append({"driver": driver, "slot": slot,
                    "id": f"{read(dev / 'vendor')[2:]}:{read(dev / 'device')[2:]}".strip(":"),
                    "vram": number(dev / "mem_info_vram_total"), "vram_used": number(dev / "mem_info_vram_used"),
                    "shared": number(dev / "mem_info_gtt_total"), "busy": number(dev / "gpu_busy_percent"),
                    "clock": clock and clock[1], "link": read(dev / "current_link_speed")})
    return out


class Specs:
    """Slow facts are read once. Live readings are read every time."""

    def __init__(self):
        self.usage = Usage()
        self.fixed: dict | None = None

    async def _fixed(self) -> dict:
        async def out(*cmd, timeout=12):
            code, text = await system.run(*cmd, timeout=timeout)
            return text if code == 0 else ""
        async def versions(*names):
            # rpm reports a failure if any one is missing, but still lists the rest
            return (await system.run("rpm", "-q", "--qf", "%{NAME} %{VERSION}-%{RELEASE}\n", *names, timeout=12))[1]
        names = ("lspci", "vainfo", "dimms", "rpm", "sway", "vulkan", "apps", "secure")
        got = await asyncio.gather(
            out("lspci", "-mm", "-nn"), out("vainfo"), system.helper("memory", timeout=10),
            versions("mesa-dri-drivers", "chromium", "flatpak", "pipewire", "bootc", "linux-firmware", "xorg-x11-drv-nvidia"),
            out("sway", "--version"), out("vulkaninfo", "--summary"),
            out("flatpak", "list", "--app", "--columns=name,version"), out("mokutil", "--sb-state"))
        facts = dict(zip(names, got))
        facts["dimms"] = read_dimms(facts["dimms"][1]) if facts["dimms"][0] == 0 else []
        facts["packages"] = dict(re.findall(r"^(\S+) (\S+)$", facts["rpm"], re.M))
        facts["cpu"] = cpu_info()
        return facts

    async def read(self, core) -> list[dict]:
        if self.fixed is None:
            self.fixed = await self._fixed()
        f = self.fixed
        lsblk, address, sound = await asyncio.gather(
            system.run("lsblk", "-J", "-b", "-d", "-o", "NAME,MODEL,SIZE,ROTA,TRAN,REV,TYPE", timeout=6),
            system.run("ip", "-j", "address", timeout=6),
            system.run("wpctl", "inspect", "@DEFAULT_AUDIO_SINK@", timeout=6))
        temps, mem, cpu = sensors(), meminfo(), f["cpu"]
        return [self._system(core, f), self._cpu(cpu, temps), self._memory(mem, f), self._graphics(f, temps),
                await self._screen(core), self._sound(sound[1]), self._storage(lsblk[1], temps),
                self._network(address[1], core), self._controllers(core), self._playing(core), self._software(f)]

    def _system(self, core, f) -> dict:
        dmi = SYS / "class/dmi/id"
        up = float(read(PROC / "uptime", "0").split()[0] or 0)
        current = core.os.get("current") or {}
        release = dict(re.findall(r'^(\w+)="?(.*?)"?$', read("/etc/os-release"), re.M))
        return section("System",
            row("Name", core.product["name"]), row("Version", current.get("version") or current.get("date")),
            row("Image", (current.get("digest") or "")[:19]), row("Built on", f"Fedora {release.get('VERSION_ID', '')}"),
            row("Kernel", platform.release()), row("Architecture", platform.machine()),
            row("Running for", f"{int(up // 3600)} h {int(up % 3600 // 60)} min"),
            row("PC", " ".join(filter(None, (read(dmi / "sys_vendor"), read(dmi / "product_name"))))),
            row("Motherboard", " ".join(filter(None, (read(dmi / "board_vendor"), read(dmi / "board_name"))))),
            row("BIOS", " ".join(filter(None, (read(dmi / "bios_version"), read(dmi / "bios_date"))))),
            row("Startup", "UEFI" if (SYS / "firmware/efi").exists() else "Legacy BIOS"),
            row("Secure Boot", f["secure"].replace("SecureBoot ", "").capitalize()),
            row("Startup options", read(PROC / "cmdline")))

    def _cpu(self, cpu, temps) -> dict:
        freq = SYS / "devices/system/cpu/cpu0/cpufreq"
        now = [n for c in (SYS / "devices/system/cpu").glob("cpu[0-9]*") if (n := number(c / "cpufreq/scaling_cur_freq"))]
        top = number(freq / "cpuinfo_max_freq")
        cache = {}
        for c in (SYS / "devices/system/cpu/cpu0/cache").glob("index*"):
            cache[read(c / "level")] = f"L{read(c / 'level')} {read(c / 'size')}"
        extras = [n for flag, n in (("avx2", "AVX2"), ("avx512f", "AVX-512"), ("aes", "AES"), ("sha_ni", "SHA"),
                                    ("svm", "AMD-V"), ("vmx", "VT-x")) if flag in cpu["flags"]]
        load = read(PROC / "loadavg").split()[:3]
        return section("Processor", row("Model", cpu["name"]),
            row("Cores", f"{cpu['cores']} cores, {cpu['threads']} threads" if cpu["cores"] else f"{cpu['threads']} threads"),
            row("In use", f"{self.usage.percent()}%"),
            row("Speed now", f"{max(now) / 1e6:.2f} GHz fastest core, {sum(now) / len(now) / 1e6:.2f} GHz average" if now else ""),
            row("Top speed", f"{top / 1e6:.2f} GHz" if top else ""),
            row("Temperature", degrees(temps, "k10temp", "coretemp", "zenpower")),
            row("Load, 1, 5 and 15 min", ", ".join(load)), row("Cache", ", ".join(cache[k] for k in sorted(cache))),
            row("Features", ", ".join(extras)), row("Power mode", read(freq / "scaling_governor")),
            row("Scaling driver", read(freq / "scaling_driver")), row("Identity", cpu["family"]), row("Microcode", cpu["microcode"]))

    def _memory(self, mem, f) -> dict:
        total, free = mem.get("MemTotal", 0), mem.get("MemAvailable", 0)
        swap = mem.get("SwapTotal", 0)
        return section("Memory", row("Available to Soirée", size(total)), row("In use", f"{size(total - free)} ({round(100 * (total - free) / total) if total else 0}%)"),
            row("Free", size(free)), row("File cache", size(mem.get("Cached", 0))),
            row("Swap", f"{size(swap - mem.get('SwapFree', 0))} of {size(swap)}" if swap else "None"),
            *[row(f"Stick {i}", d) for i, d in enumerate(f["dimms"], 1)])

    def _graphics(self, f, temps) -> dict:
        rows = []
        pci = {m[0]: f"{m[1]} {m[2]}" for m in re.findall(r'^(\S+) "[^"]*(?:VGA|3D|Display)[^"]*" "([^"]*?)(?: \[\w{4}\])?" "([^"]*?)(?: \[\w{4}\])?"', f["lspci"], re.M)}
        for card in graphics_cards():
            short = card["slot"].removeprefix("0000:")
            rows += [row("Chip", pci.get(short) or card["id"]), row("Driver", card["driver"]), row("Device ID", card["id"]),
                     row("In use", f"{card['busy']}%" if card["busy"] is not None else ""),
                     row("Speed now", f"{card['clock']} MHz" if card["clock"] else ""),
                     row("Own memory", f"{size(card['vram_used'])} of {size(card['vram'])}" if card["vram"] else ""),
                     row("Shared memory", f"up to {size(card['shared'])}" if card["shared"] else ""), row("Slot", card["slot"]),
                     row("Link", card["link"])]
        vulkan = re.search(r"apiVersion\s*=\s*(\S+)", f["vulkan"])
        return section("Graphics", *rows, row("Temperature", degrees(temps, "amdgpu", "nouveau", "xe", "i915")),
            row("Mesa", f["packages"].get("mesa-dri-drivers")), row("NVIDIA driver", f["packages"].get("xorg-x11-drv-nvidia")),
            row("Vulkan", vulkan and vulkan[1]), row("Hardware video decoding", read_vainfo(f["vainfo"]) or "None found"))

    async def _screen(self, core) -> dict:
        try:
            s = await core.sway.screen()
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            s = None
        if not s:
            return section("TV and picture", row("TV", "None found"))
        e, m = tv_edid(s["name"]), s.get("current_mode") or {}
        cm = e.get("cm")
        inches = round(((cm[0] ** 2 + cm[1] ** 2) ** .5) / 2.54) if cm else None
        light = ", ".join(filter(None, (f"peak {e['max_nits']} nits" if e.get("max_nits") else "",
                                        f"full screen {e['frame_nits']} nits" if e.get("frame_nits") else "")))
        kinds = [n for k, n in (("hdr10", "HDR10"), ("hlg", "HLG"), ("dolby_vision", "Dolby Vision")) if e[k]]
        best = [f"{x['height']}p at {x['refresh'] / 1000:.2f} Hz" if x["height"] < 2160 else f"4K at {x['refresh'] / 1000:.2f} Hz"
                for x in (core.screen_info or {}).get("modes", [])]
        return section("TV and picture",
            row("TV", e.get("name") or f"{s.get('make', '')} {s.get('model', '')}"), row("Made by", s.get("make")), row("Model year", e.get("year")),
            row("Size", f"about {inches} inches" if inches and inches > 10 else ""), row("Connection", s["name"]),
            row("Showing", f"{m.get('width')} x {m.get('height')} at {m.get('refresh', 0) / 1000:.3f} Hz"), row("Interface scale", s.get("scale")),
            row("HDR on this TV", ", ".join(kinds) or "Not reported"), row("HDR now", "On" if s.get("hdr") else "Off"),
            row("Brightness", light), row("Wide color", "BT.2020" if e["bt2020"] else ""), row("HDMI 2.1 link", e.get("frl")),
            row("Variable refresh rate", {"enabled": "On", "disabled": "Off"}.get(s.get("adaptive_sync_status"), "")),
            row("Drawing with", {"gles2": "OpenGL", "vulkan": "Vulkan, ready for HDR"}.get(core.renderer, core.renderer)), row("Pixel order", s.get("subpixel_hinting") if s.get("subpixel_hinting") != "unknown" else ""),
            row("TV sound formats", ", ".join(e["audio"])), row("All modes", ", ".join(dict.fromkeys(best))))

    def _sound(self, text) -> dict:
        p = dict(re.findall(r'([\w.]+) = "(.*?)"', text))
        if not p.get("node.name") or p["node.name"] == "auto_null":
            return section("Sound", row("Playing through", "No sound output found"))
        return section("Sound", row("Playing through", p.get("node.description")), row("Device", p.get("alsa.card_name")),
            row("Output", p.get("alsa.name") or p.get("device.profile.description")), row("Speed", p.get("node.max-latency")),
            row("Internal name", p["node.name"]))

    def _storage(self, text, temps) -> dict:
        rows = []
        try:
            for d in json.loads(text)["blockdevices"]:
                if d["type"] != "disk" or d["name"].startswith(("zram", "loop")) or not int(d["size"] or 0):
                    continue
                kind = "NVMe SSD" if d["tran"] == "nvme" else "Hard drive" if d["rota"] else "SSD"
                rows.append(row(d["name"], ", ".join(filter(None, ((d["model"] or "").strip(), size(int(d["size"]), 1000), kind, d["rev"] and f"firmware {d['rev'].strip()}")))))
        except (ValueError, KeyError, TypeError):
            pass
        for place, label in ((Path("/var"), "Space for apps"), (Path("/boot"), "Startup partition")):
            try:
                u = shutil.disk_usage(place)
                rows.append(row(label, f"{size(u.free)} free of {size(u.total)}"))
            except OSError:
                pass
        return section("Storage", *rows, row("Temperature", degrees(temps, "nvme", "drivetemp")))

    def _network(self, text, core) -> dict:
        rows = [row("Connected by", {"ethernet": "Cable", "wifi": "Wi-Fi"}.get(core.net.get("kind"), "Not connected")), row("Network", core.net.get("name"))]
        try:
            for i in json.loads(text):
                name, dev = i["ifname"], SYS / "class/net" / i["ifname"]
                if name == "lo" or not (dev / "device").exists():
                    continue
                speed = number(dev / "speed")
                four = [a["local"] for a in i.get("addr_info", []) if a["family"] == "inet"]
                six = [a["local"] for a in i.get("addr_info", []) if a["family"] == "inet6" and a.get("scope") == "global"]
                rows += [row(name, ", ".join(filter(None, ("connected" if i.get("operstate") == "UP" else "not connected",
                             f"{speed / 1000:g} Gbps" if speed and speed > 0 else "", (dev / "device/driver").resolve().name)))),
                         row(f"{name} address", ", ".join(four)), row(f"{name} IPv6", ", ".join(six[:1])), row(f"{name} MAC", i.get("address"))]
        except (ValueError, KeyError, TypeError):
            pass
        dns = re.findall(r"^nameserver (\S+)", read("/run/systemd/resolve/resolv.conf") or read("/etc/resolv.conf"), re.M)
        return section("Network", *rows, row("DNS", ", ".join(dns)))

    def _controllers(self, core) -> dict:
        rows = [row({"remote": "TV remote", "gamepad": "Controller"}[c["kind"]], c["name"]) for c in core.controls.listing()]
        phones = len(core.phones)
        return section("Remotes and controllers", *rows, row("Last remote button", core.controls.last_button and f"{core.controls.last_button['name']} ({core.controls.last_button['id']})"),
            row("Phones connected", str(phones)), row("Phones paired", str(len(core.store.data["remotes"]))),
            row("TV remote link", ", ".join(p.name for p in Path("/dev").glob("cec*")) or "No HDMI-CEC adapter found"),
            row("Virtual keyboard", type(core.sink).__name__.replace("Sink", "")))

    def _playing(self, core) -> dict:
        run, v = core.running, core.video
        failed, why = getattr(core, "failed", None), []
        if failed:      # an app that closed before its window came, and what it said last
            ago = int((time.time() - failed["at"]) // 60)
            why = [row("Didn't open", f"{failed['app']}, {ago} min ago" if ago else f"{failed['app']}, just now"),
                   *[row(f"It said ({n})", line) for n, line in enumerate(failed["lines"] or ["Nothing"], 1)]]
        if not run:
            return section("App in use", row("App", "None"), *why)
        return section("App in use", row("App", run["app"]["name"]), row("Type", run["app"]["kind"]), row("Open for", f"{int((time.monotonic() - run['started']) // 60)} min"),
            row("Video", f"{v['height']}p at {v['fps']:.3f} frames a second" if v.get("playing") and v.get("fps") else "Nothing playing"),
            row("Package", run["app"].get("flatpak")), row("Process", str(run["proc"].pid)), *why)

    def _software(self, f) -> dict:
        p = f["packages"]
        apps = [l.split("\t") for l in f["apps"].splitlines() if l]
        return section("Software", row("Window manager", f["sway"]), row("Home screen browser", p.get("chromium")), row("Sound system", p.get("pipewire")),
            row("App system", p.get("flatpak")), row("Update system", p.get("bootc")), row("Firmware pack", p.get("linux-firmware")),
            row("Python", platform.python_version()), *[row(a[0], a[1] if len(a) > 1 and a[1] else "installed") for a in apps])
