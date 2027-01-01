"""Surround sound from separate speakers, such as several Bluetooth speakers.

Each speaker gets a place in the room. Soirée makes one sound output that apps
play to, and sends each speaker its own part of it. Wireless speakers all play
a little late, each by a different amount, so every speaker can be held back by
some milliseconds until they land together. That is set by ear in Settings.

How it is done, with PipeWire's own tools:
- `pw-cli` makes one output called "Surround sound" with the channels the
  speakers cover. Apps play to it.
- Most sound is only stereo, so a small mixer (`pipewire -c` with a filter
  chain) passes every channel on and adds the front sound to the centre,
  subwoofer and rear channels. It writes into a second, inner output.
- One `pw-loopback` per speaker carries that speaker's channels from the inner
  output to it, with its delay.
- The sound system is asked to work in small steps (about 5 ms) while this is
  on, because a delay is only exact to one step.

The first half of this file only works things out and touches nothing. The
`Surround` class at the end runs the tools.
"""
from __future__ import annotations

import array
import asyncio
import json
import logging
import math
import random
import signal
import struct
import sys
import wave
from pathlib import Path

log = logging.getLogger("nokaze.surround")

SINK = "soiree_surround"            # the output apps play to
MIX = "soiree_mix"                  # the inner output the speakers are fed from, after the fill
ORDER = ["FL", "FR", "FC", "LFE", "RL", "RR"]
STEP_FRAMES = 256                   # the sound system's step while surround is on: 5.3 ms at 48 kHz
MAX_DELAY_MS = 600
RATE = 48000

# Where a speaker can go. take: the channels it plays. give: how they reach the
# speaker. A single speaker that plays one channel gets it as mono, on both of
# its own sides.
ROLES = {
    "front":       {"name": "Front, left and right", "take": ["FL", "FR"], "give": ["FL", "FR"]},
    "front_left":  {"name": "Front left",  "take": ["FL"],  "give": ["MONO"]},
    "front_right": {"name": "Front right", "take": ["FR"],  "give": ["MONO"]},
    "center":      {"name": "Centre",      "take": ["FC"],  "give": ["MONO"]},
    "sub":         {"name": "Subwoofer",   "take": ["LFE"], "give": ["MONO"]},
    "rear":        {"name": "Rear, left and right", "take": ["RL", "RR"], "give": ["FL", "FR"]},
    "rear_left":   {"name": "Rear left",   "take": ["RL"],  "give": ["MONO"]},
    "rear_right":  {"name": "Rear right",  "take": ["RR"],  "give": ["MONO"]},
}


class Problem(Exception):
    """A speaker plan that can't work, in words for the screen."""


def check(speakers: list[dict]) -> None:
    """Every channel is played by one speaker, and the two front channels are covered."""
    taken: dict[str, str] = {}
    seen = set()
    for s in speakers:
        if s.get("role") not in ROLES:
            raise Problem("Choose a place for every speaker.")
        if s["sink"] in seen:
            raise Problem("A speaker can only have one place.")
        seen.add(s["sink"])
        for channel in ROLES[s["role"]]["take"]:
            if channel in taken:
                raise Problem(f"Two speakers are in the same place: {ROLES[s['role']]['name'].lower()}.")
            taken[channel] = s["sink"]
    if speakers and not {"FL", "FR"} <= set(taken):
        raise Problem("The front needs both sides: one speaker for left and right, or one for each.")


def layout(speakers: list[dict]) -> list[str]:
    """The channels the speakers cover together, in the usual order."""
    have = {c for s in speakers for c in ROLES[s["role"]]["take"]}
    return [c for c in ORDER if c in have]


def layout_name(channels: list[str]) -> str:
    """'5.1', '4.0', 'Stereo' and so on."""
    full = len([c for c in channels if c != "LFE"])
    sub = 1 if "LFE" in channels else 0
    return "Stereo" if (full, sub) == (2, 0) else f"{full}.{sub}"


def essential(speakers: list[dict]) -> set[str]:
    """The speakers sound can't do without: the ones that carry the front."""
    return {s["sink"] for s in speakers if {"FL", "FR", "FC"} & set(ROLES[s["role"]]["take"])}


def ready(speakers: list[dict], present: set[str]) -> bool:
    """Whether surround can play now. With a front speaker switched off it
    stands down, so the TV doesn't go silent."""
    try:
        check(speakers)
    except Problem:
        return False
    return bool(speakers) and essential(speakers) <= present


def shift(speakers: list[dict], sink: str, ms: int) -> list[dict]:
    """Moves one speaker later (plus) or earlier (minus). A speaker can only be
    held back, never hurried, so 'earlier' past zero holds all the others back
    instead. The smallest delay always ends up at zero."""
    out = [dict(s) for s in speakers]
    for s in out:
        if s["sink"] == sink:
            s["delay_ms"] = s.get("delay_ms", 0) + ms
    low = min((s.get("delay_ms", 0) for s in out), default=0)
    for s in out:
        s["delay_ms"] = min(MAX_DELAY_MS, s.get("delay_ms", 0) - low)
    return out


def lateness(plan: dict) -> int:
    """How late the sound is against the picture, in ms: what the front speakers
    are held back by, plus what the owner added for the speakers' own slowness."""
    front = [int(s.get("delay_ms", 0)) for s in plan.get("speakers") or [] if {"FL", "FR"} & set(ROLES[s["role"]]["take"])]
    return max(front, default=0) + int(plan.get("late_ms") or 0)


# Most sound is stereo: streaming sites, music, and browsers even when the output has more
# channels. Left alone, only the front speakers would play. The mixer passes every channel
# through and adds the two front channels to the others.
FILLS = {
    "effect": {"name": "Surround effect", "same": 0.6, "other": -0.4, "delay": 0.012, "middle": 0.5},
    "same": {"name": "Same on every speaker", "same": 1.0, "other": 0.0, "delay": 0.0, "middle": 0.5},
    "off": {"name": "Front only", "same": 0.0, "other": 0.0, "delay": 0.0, "middle": 0.0},
}


def mixer_config(channels: list[str], mode: str) -> str:
    """Settings for the small program between the two outputs."""
    how = FILLS.get(mode) or FILLS["effect"]
    nodes = ['{ type = builtin name = in%s label = copy }' % c for c in channels]
    links = []

    def mix(name, *parts):
        """A node that adds its parts up. Each part is (where it comes from, how loud)."""
        gains = " ".join('"Gain %d" = %.3f' % (n + 1, gain) for n, (_, gain) in enumerate(parts))
        nodes.append('{ type = builtin name = %s label = mixer control = { %s } }' % (name, gains))
        links.extend('{ output = "%s" input = "%s:In %d" }' % (source, name, n + 1) for n, (source, _) in enumerate(parts))

    for c in channels:
        own = (f"in{c}:Out", 1.0)
        if c in ("FL", "FR") or "FL" not in channels or "FR" not in channels:
            mix("out" + c, own)
        elif c in ("RL", "RR"):
            left, right = (how["same"], how["other"]) if c == "RL" else (how["other"], how["same"])
            mix("fill" + c, ("inFL:Out", left), ("inFR:Out", right))
            nodes.append('{ type = builtin name = late%s label = delay config = { "max-delay" = 1 } control = { "Delay (s)" = %.3f } }'
                         % (c, how["delay"]))
            links.append('{ output = "fill%s:Out" input = "late%s:In" }' % (c, c))
            mix("out" + c, own, (f"late{c}:Out", 1.0))
        elif c == "LFE":
            mix("fillLFE", ("inFL:Out", how["middle"]), ("inFR:Out", how["middle"]))
            nodes.append('{ type = builtin name = low label = bq_lowpass control = { "Freq" = 120.0 "Q" = 0.707 } }')
            links.append('{ output = "fillLFE:Out" input = "low:In" }')
            mix("outLFE", own, ("low:Out", 1.0))
        else:
            mix("out" + c, own, ("inFL:Out", how["middle"]), ("inFR:Out", how["middle"]))
    places = " ".join(channels)
    return """context.properties = { log.level = 0 }
context.spa-libs = { audio.convert.* = audioconvert/libspa-audioconvert  support.* = support/libspa-support }
context.modules = [
    { name = libpipewire-module-rt flags = [ ifexists nofail ] }
    { name = libpipewire-module-protocol-native }
    { name = libpipewire-module-client-node }
    { name = libpipewire-module-adapter }
    { name = libpipewire-module-filter-chain
      args = {
        node.description = "Surround mixer"
        filter.graph = {
          nodes = [
            %s
          ]
          links = [
            %s
          ]
          inputs = [ %s ]
          outputs = [ %s ]
        }
        capture.props = { node.name = "soiree_mixer_take" target.object = "%s" stream.capture.sink = true audio.position = [ %s ] stream.dont-remix = true node.dont-fallback = true node.dont-reconnect = true }
        playback.props = { node.name = "soiree_mixer_give" target.object = "%s" audio.position = [ %s ] stream.dont-remix = true node.dont-fallback = true node.dont-reconnect = true }
      }
    }
]
""" % ("\n            ".join(nodes), "\n            ".join(links), " ".join(f'"in{c}:In"' for c in channels),
       " ".join(f'"out{c}:Out"' for c in channels), SINK, places, MIX, places)


def _props(items: dict) -> str:
    """Settings in the form PipeWire's tools read."""
    parts = []
    for key, value in items.items():
        if isinstance(value, bool):
            parts.append(f"{key}={'true' if value else 'false'}")
        elif isinstance(value, list):
            parts.append(f"{key}=[ {' '.join(value)} ]")
        else:
            parts.append(f"{key}={json.dumps(str(value))}")
    return "{ " + " ".join(parts) + " }"


def sink_props(channels: list[str], name: str = SINK) -> str:
    extra = 'node.description="Surround sound" monitor.channel-volumes=true' if name == SINK else 'node.description="Surround sound, inner" priority.session=0'
    return ('{ factory.name=support.null-audio-sink node.name="%s" media.class=Audio/Sink audio.position=[ %s ] %s monitor.passthrough=true object.linger=true }'
            % (name, " ".join(channels), extra))


def loop_command(number: int, speaker: dict) -> list[str]:
    """The command that carries one speaker's channels to it, held back by its delay.
    If the speaker goes away the carrier stops. It must never fall back to another
    output: the fallback is the surround output itself, and that would howl."""
    role = ROLES[speaker["role"]]
    take = _props({"target.object": MIX, "stream.capture.sink": True, "audio.position": role["take"],
                   "stream.dont-remix": True, "node.name": f"soiree_take_{number}"})
    give = _props({"target.object": speaker["sink"], "audio.position": role["give"], "node.dont-fallback": True,
                   "node.dont-reconnect": True, "node.name": f"soiree_give_{number}"})
    return ["pw-loopback", "-n", f"soiree-speaker-{number}", f"--capture-props={take}", f"--playback-props={give}",
            "--delay", f"{speaker.get('delay_ms', 0) / 1000:.3f}"]


def real_sinks(dump: str) -> list[dict]:
    """The sound outputs a `pw-dump` lists, without Soirée's own."""
    try:
        objects = json.loads(dump)
    except ValueError:
        return []
    found = []
    for o in objects:
        props = (o.get("info") or {}).get("props") or {}
        name = props.get("node.name")
        if props.get("media.class") != "Audio/Sink" or not name or name in (SINK, MIX):
            continue
        found.append({"id": o["id"], "sink": name, "label": props.get("node.description") or props.get("node.nick") or name,
                      "bluetooth": props.get("device.api") == "bluez5" or name.startswith("bluez_output")})
    return sorted(found, key=lambda s: (s["bluetooth"], s["label"].lower()))


def own_sink(dump: str, name: str = SINK) -> dict | None:
    """One of Soirée's own outputs, if it exists: its number and channels."""
    try:
        objects = json.loads(dump)
    except ValueError:
        return None
    for o in objects:
        info = o.get("info") or {}
        props = info.get("props") or {}
        if props.get("node.name") == name and props.get("media.class") == "Audio/Sink":
            return {"id": o["id"], "channels": [c for c in str(props.get("audio.position", "")).strip("[] ").replace(",", " ").split() if c]}
    return None


# --- Test sounds ---------------------------------------------------------------

def _write(path: Path, channels: int, frames: list[list[int]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack(f"<{channels}h", *f) for f in frames))
    return path


def click_track(path: Path, channels: int, sounding: list[int], period: float = 0.6, seconds: float = 24) -> Path:
    """A sharp click at a steady beat, on the chosen channels at the same instant.
    Two speakers that are in time make it sound like one click."""
    frames = [[0] * channels for _ in range(int(RATE * seconds))]
    burst = [int(24000 * math.sin(2 * math.pi * 1400 * i / RATE) * math.exp(-i / (0.0015 * RATE))) for i in range(int(0.008 * RATE))]
    at = 0.25
    while at + 0.01 < seconds:
        start = int(at * RATE)
        for i, v in enumerate(burst):
            for c in sounding:
                frames[start + i][c] = v
        at += period
    return _write(path, channels, frames)


def chime(path: Path, channels: int, sounding: list[int], seconds: float = 24) -> Path:
    """Two soft notes that repeat, for finding out which speaker is which."""
    frames = [[0] * channels for _ in range(int(RATE * seconds))]
    note = int(0.22 * RATE)
    at = 0.2
    while at + 0.6 < seconds:
        for n, pitch in enumerate((587.33, 880.0)):
            start = int((at + n * 0.24) * RATE)
            for i in range(note):
                fade = min(1, i / (0.01 * RATE)) * math.exp(-i / (0.09 * RATE))
                v = int(11000 * fade * math.sin(2 * math.pi * pitch * i / RATE))
                for c in sounding:
                    frames[start + i][c] = v
        at += 1.4
    return _write(path, channels, frames)


def hiss(path: Path, channels: int, sounding: list[int], seconds: float = 24) -> Path:
    """Soft rushing noise in bursts, for matching how loud the speakers are."""
    rng = random.Random(7)
    frames = [[0] * channels for _ in range(int(RATE * seconds))]
    burst, low = int(0.7 * RATE), 0.0
    at = 0.2
    while at + 0.8 < seconds:
        start = int(at * RATE)
        for i in range(burst):
            low += 0.12 * (rng.uniform(-1, 1) - low)                   # takes the harsh top off
            fade = min(1, i / (0.03 * RATE), (burst - i) / (0.03 * RATE))
            v = int(30000 * fade * low)
            for c in sounding:
                frames[start + i][c] = v
        at += 1.2
    return _write(path, channels, frames)


SOUNDS = {"click": click_track, "chime": chime, "hiss": hiss}


# --- Timing with a microphone --------------------------------------------------
#
# A speaker plays short bursts of noise at uneven moments. One recording holds two things
# side by side: what was sent, and what the microphone heard. Sliding one along the other
# until the bursts line up gives how late that speaker is. The microphone's own slowness is
# the same for every speaker, so it drops out when speakers are compared.

PULSES = [0.30, 0.52, 0.93, 1.21, 1.77, 2.06, 2.64, 3.05, 3.31, 3.86]      # uneven, so only one shift lines them up
SURE = 2.0                          # how much better the best shift must be than any other
FARTHEST_MS = 1100                  # the most lateness that is looked for


def pulses(path: Path, channels: int, sounding: list[int]) -> Path:
    rng = random.Random(11)
    frames = [[0] * channels for _ in range(int(RATE * (PULSES[-1] + 0.3)))]
    length, edge = int(0.03 * RATE), int(0.001 * RATE)
    for at in PULSES:
        start = int(at * RATE)
        for i in range(length):
            v = int(20000 * min(1, i / edge, (length - i) / edge) * rng.uniform(-1, 1))
            for c in sounding:
                frames[start + i][c] = v
    return _write(path, channels, frames)


def loudness(samples) -> list[int]:
    """How loud it is in each millisecond."""
    step = RATE // 1000
    return [sum(map(abs, samples[i:i + step])) for i in range(0, len(samples) - step + 1, step)]


def arrival(sent, heard, farthest_ms: int = FARTHEST_MS) -> tuple[int, float] | None:
    """How many ms after `sent` the same bursts show up in `heard`, and how sure that is
    (2 and up is trustworthy). None when one of them is silent."""
    a, b = loudness(sent), loudness(heard)
    rise_a = [max(0, a[i] - a[i - 2]) for i in range(2, len(a))]        # where the sound jumps up: the start of a burst
    rise_b = [max(0, b[i] - b[i - 2]) for i in range(2, len(b))]
    top = max(rise_a, default=0)
    if top < 2000 or max(rise_b, default=0) == 0:
        return None
    marks = [(i, v) for i, v in enumerate(rise_a) if v > top * 0.25]
    scores = [sum(v * rise_b[i + lag] for i, v in marks if i + lag < len(rise_b)) for lag in range(farthest_ms)]
    best = max(range(len(scores)), key=scores.__getitem__)
    if scores[best] <= 0:
        return None
    other = max((v for lag, v in enumerate(scores) if abs(lag - best) > 40), default=0)
    return best, (scores[best] / other if other else 99.0)


def settle(speakers: list[dict], heard: dict[str, int]) -> tuple[list[dict], int | None]:
    """New delays from what the microphone heard ({speaker: ms late, with its present delay}).
    Every speaker that was heard waits for the slowest one. Also gives how late the sound
    then is against the picture, when a front speaker was heard."""
    if not heard:
        return [dict(s) for s in speakers], None
    slowest = max(heard.values())
    out = [dict(s, delay_ms=int(s.get("delay_ms", 0)) + slowest - heard[s["sink"]]) if s["sink"] in heard else dict(s) for s in speakers]
    low = min(s.get("delay_ms", 0) for s in out if s["sink"] in heard)
    for s in out:
        s["delay_ms"] = max(0, min(MAX_DELAY_MS, int(s.get("delay_ms", 0)) - low))
    front = [s["delay_ms"] for s in out if s["sink"] in heard and {"FL", "FR"} & set(ROLES[s["role"]]["take"])]
    return out, (max(0, min(500, slowest - low - max(front))) if front else None)


def microphones(dump: str) -> list[dict]:
    """The microphones a `pw-dump` lists."""
    try:
        objects = json.loads(dump)
    except ValueError:
        return []
    found = []
    for o in objects:
        props = (o.get("info") or {}).get("props") or {}
        name = props.get("node.name")
        if props.get("media.class") == "Audio/Source" and name and not name.startswith("soiree_"):
            found.append({"id": o["id"], "source": name, "label": props.get("node.description") or props.get("node.nick") or name})
    return sorted(found, key=lambda m: m["label"].lower())


# --- Doing it -------------------------------------------------------------------

async def _end(proc) -> None:
    if proc.returncode is None:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except asyncio.TimeoutError:
            proc.kill()


class Surround:
    """Keeps the sound system matching the saved speaker plan. `keep()` may be
    called again and again: it only changes what differs."""

    def __init__(self, run, folder: Path):
        self.run = run                      # async (program, *args, timeout=) -> (code, output)
        self.folder = Path(folder)          # where test sounds are written
        self.loops: dict[str, tuple[asyncio.subprocess.Process, tuple]] = {}
        self.active = False                 # whether the surround output is the one apps use now
        self.player: asyncio.Task | None = None
        self.present: list[dict] = []
        self.numbers: dict[str, int] = {}
        self.late_set: int | None = None
        self.volumes: dict[str, tuple] = {}
        self.mixer: tuple[asyncio.subprocess.Process, tuple] | None = None
        self.lock = asyncio.Lock()          # one change to the sound system at a time
        self.mics: list[dict] = []
        self.testing = False                # a test sound is playing: nothing is added to it

    async def look(self) -> str:
        code, out = await self.run("pw-dump", timeout=8)
        self.present = real_sinks(out) if code == 0 else []
        self.mics = microphones(out) if code == 0 else []
        return out if code == 0 else ""

    async def keep(self, plan: dict | None) -> None:
        async with self.lock:
            await self._keep(plan)

    async def _keep(self, plan: dict | None) -> None:
        dump = await self.look()
        speakers = (plan or {}).get("speakers") or []
        here = {s["sink"] for s in self.present}
        if not plan or not plan.get("on") or not ready(speakers, here):
            await self.stand_down(dump)
            return
        channels = layout(speakers)
        made = False
        for name in (SINK, MIX):
            found = own_sink(dump, name)
            if found and found["channels"] != channels:       # a different set of places: start the outputs afresh
                await self.stop_mixer()
                await self.stop_loops()
                await self.run("pw-cli", "destroy", str(found["id"]), timeout=6)
                found = None
            if not found:
                await self.run("pw-cli", "create-node", "adapter", sink_props(channels, name), timeout=6)
                made = True
        if made:
            dump = await self.look()
        mine, inner = own_sink(dump), own_sink(dump, MIX)
        if not mine or not inner:
            log.warning("The surround output could not be made.")
            return
        if made:
            await self.run("wpctl", "set-volume", str(inner["id"]), "1.0", timeout=6)
        if not self.active:
            await self.run("pw-metadata", "-n", "settings", "0", "clock.force-quantum", str(STEP_FRAMES), timeout=6)
            await self.run("wpctl", "set-default", str(mine["id"]), timeout=6)
            self.active, self.late_set = True, None
        late = lateness(plan)
        if late != self.late_set:       # tells players how late the sound is, so they can hold the picture back
            await self.run("pw-cli", "set-param", str(mine["id"]), "ProcessLatency", "{ ns = %d }" % (late * 1_000_000), timeout=6)
            self.late_set = late
        ids = {s["sink"]: s["id"] for s in self.present}
        for s in speakers:
            number = self.numbers.setdefault(s["sink"], max(self.numbers.values(), default=0) + 1)
            want = (s["role"], int(s.get("delay_ms", 0)))
            running = self.loops.get(s["sink"])
            if running and (running[0].returncode is not None or running[1] != want or s["sink"] not in here):
                await self.stop_loop(s["sink"])
                running = None
            if not running and s["sink"] in here:
                proc = await asyncio.create_subprocess_exec(*loop_command(number, s), stdout=asyncio.subprocess.DEVNULL,
                                                            stderr=asyncio.subprocess.DEVNULL)
                self.loops[s["sink"]] = (proc, want)
            volume = round(float(s.get("volume", 1.0)), 2)
            if s["sink"] in here and self.volumes.get(s["sink"]) != (ids[s["sink"]], volume):     # a speaker that came back is set again
                await self.run("wpctl", "set-volume", str(ids[s["sink"]]), f"{volume:.2f}", timeout=6)
                self.volumes[s["sink"]] = (ids[s["sink"]], volume)
        for sink in [k for k in self.loops if k not in {s["sink"] for s in speakers}]:
            await self.stop_loop(sink)
        await self.keep_mixer(channels, "off" if self.testing else plan.get("fill") or "effect")

    async def keep_mixer(self, channels: list[str], mode: str) -> None:
        """The mixer always runs while surround is on: every sound passes through it."""
        want = (tuple(channels), mode if mode in FILLS else "effect")
        if self.mixer and (self.mixer[0].returncode is not None or self.mixer[1] != want):
            await self.stop_mixer()
        if not self.mixer:
            self.folder.mkdir(parents=True, exist_ok=True)
            path = self.folder / "mixer.conf"
            path.write_text(mixer_config(channels, want[1]))
            proc = await asyncio.create_subprocess_exec("pipewire", "-c", str(path), stdout=asyncio.subprocess.DEVNULL,
                                                        stderr=asyncio.subprocess.DEVNULL)
            self.mixer = (proc, want)

    async def stop_mixer(self) -> None:
        if self.mixer:
            proc, self.mixer = self.mixer[0], None
            await _end(proc)

    async def stand_down(self, dump: str = "") -> None:
        """Sound goes back to the ordinary output."""
        await self.stop_sound()
        await self.stop_mixer()
        await self.stop_loops()
        found = [f for f in (own_sink(dump, name) for name in (SINK, MIX)) if f] if dump else []
        if self.active or found:
            await self.run("wpctl", "clear-default", timeout=6)
            await self.run("pw-metadata", "-n", "settings", "0", "clock.force-quantum", "0", timeout=6)
            for f in found:
                await self.run("pw-cli", "destroy", str(f["id"]), timeout=6)
        self.active, self.volumes = False, {}

    async def stop_loop(self, sink: str) -> None:
        proc, _ = self.loops.pop(sink)
        await _end(proc)

    async def stop_loops(self) -> None:
        for sink in list(self.loops):
            await self.stop_loop(sink)

    # Test sounds. One at a time; a new one replaces the old.

    async def sound(self, kind: str, channels: list[str], sounding: list[str], target: str = SINK) -> None:
        await self.stop_sound(keep_testing=target == SINK)
        if target == SINK:
            await self.plain()
        index = [channels.index(c) for c in sounding if c in channels]
        path = SOUNDS[kind](self.folder / f"{kind}-{'-'.join(channels)}-{'-'.join(sounding)}.wav", len(channels), index)
        self.player = asyncio.ensure_future(self._play(path, channels, target))

    async def plain(self) -> None:
        """The mixer starts again without the fill, so a test sound stays on the speaker it is sent to."""
        if self.testing:
            return
        async with self.lock:
            self.testing = True
            if self.mixer and self.mixer[1][1] != "off":
                await self.keep_mixer(list(self.mixer[1][0]), "off")
                await asyncio.sleep(0.8)

    async def mic_port(self, source: str) -> str | None:
        """Where a microphone's sound comes out."""
        _, out = await self.run("pw-link", "-o", timeout=6)
        return next((line.strip() for line in out.splitlines() if line.strip().startswith(source + ":capture_")), None)

    async def hear(self, port: str, channels: list[str], sounding: list[str]) -> tuple[int, float] | None:
        """Plays the bursts on some channels and returns how late the microphone at `port` heard them."""
        self.folder.mkdir(parents=True, exist_ok=True)
        out = self.folder / "heard.wav"
        out.unlink(missing_ok=True)
        quiet = {"stdout": asyncio.subprocess.DEVNULL, "stderr": asyncio.subprocess.DEVNULL}
        ear = await asyncio.create_subprocess_exec(
            "pw-record", "--target", "0", "-P", "{ node.name=soiree_ear }", "--channels", "2", "--channel-map", "AUX0,AUX1",
            "--rate", str(RATE), "--format", "s16", str(out), **quiet)
        try:
            await asyncio.sleep(0.9)
            await self.run("pw-link", f"{SINK}:monitor_{sounding[0]}", "soiree_ear:input_AUX0", timeout=6)
            await self.run("pw-link", port, "soiree_ear:input_AUX1", timeout=6)
            await asyncio.sleep(0.5)
            index = [channels.index(c) for c in sounding]
            path = pulses(self.folder / f"pulses-{'-'.join(channels)}-{'-'.join(sounding)}.wav", len(channels), index)
            play = await asyncio.create_subprocess_exec(
                "pw-cat", "-p", "--target", SINK, "--channels", str(len(channels)), "--channel-map", ",".join(channels),
                "-P", "{ stream.dont-remix=true }", str(path), **quiet)
            await asyncio.wait_for(play.wait(), 20)
            await asyncio.sleep(FARTHEST_MS / 1000 + 0.2)
        finally:
            if ear.returncode is None:
                ear.send_signal(signal.SIGINT)
                try:
                    await asyncio.wait_for(ear.wait(), 4)
                except asyncio.TimeoutError:
                    ear.kill()
        try:
            with wave.open(str(out)) as w:
                if w.getnchannels() != 2 or w.getsampwidth() != 2:
                    return None
                both = array.array("h", w.readframes(w.getnframes()))
        except (OSError, EOFError, wave.Error):
            return None
        if sys.byteorder == "big":
            both.byteswap()
        return arrival(both[0::2], both[1::2])

    async def calibrate(self, plan: dict, port: str, tell=None) -> dict:
        """Listens to each speaker in turn through a microphone. Changes nothing itself: it returns
        {"speakers": the plan's speakers with new delays, "late_ms": or None, "heard": {speaker: ms late before},
        "missed": [speakers that weren't heard]}."""
        if not self.active:
            raise Problem("Switch surround sound on first.")
        await self.stop_sound(keep_testing=True)
        await self.plain()
        speakers = plan.get("speakers") or []
        channels, here = layout(speakers), {s["sink"] for s in self.present}
        heard, missed = {}, []
        try:
            todo = [s for s in speakers if s["sink"] in here]
            for n, s in enumerate(todo):
                if tell:
                    await tell({"label": s.get("label") or s["sink"], "n": n + 1, "of": len(todo)})
                got = None
                for _ in range(2):                              # a second try, in case someone spoke over the first
                    got = await self.hear(port, channels, ROLES[s["role"]]["take"])
                    if got and got[1] >= SURE:
                        break
                if got and got[1] >= SURE:
                    heard[s["sink"]] = got[0]
                else:
                    missed.append(s["sink"])
        finally:
            self.testing = False
        if not heard:
            raise Problem("The microphone didn't hear the speakers. Turn the volume up, put the microphone where you sit, and try again.")
        new, late = settle(speakers, heard)
        return {"speakers": new, "late_ms": late, "heard": heard, "missed": missed}

    async def _play(self, path: Path, channels: list[str], target: str) -> None:
        proc = None
        try:
            for _ in range(8):          # a few minutes at most, in case nobody stops it
                proc = await asyncio.create_subprocess_exec(
                    "pw-cat", "-p", "--target", target, "--channels", str(len(channels)), "--channel-map", ",".join(channels),
                    "-P", "{ stream.dont-remix=true }" if target == SINK else "{ }", str(path),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                if await proc.wait() != 0:
                    return
        except asyncio.CancelledError:
            if proc and proc.returncode is None:
                proc.terminate()
            raise

    async def stop_sound(self, keep_testing: bool = False) -> None:
        if self.player and not self.player.done():
            self.player.cancel()
            try:
                await self.player
            except (asyncio.CancelledError, Exception):
                pass
        self.player = None
        if not keep_testing:
            self.testing = False        # the next keep() brings the fill back
