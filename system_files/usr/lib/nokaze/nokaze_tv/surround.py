"""Surround sound from separate speakers, such as several Bluetooth speakers.

Each speaker gets a place in the room. Soirée makes one sound output that apps
play to, and sends each speaker its own part of it. Wireless speakers all play
a little late, each by a different amount, so every speaker can be held back by
some milliseconds until they land together. That is set with a microphone, or
by ear, in Settings.

How it is done, with PipeWire's own tools:
- One output called "Surround sound", with the channels the speakers cover.
  Apps play to it. It is a small `pipewire -c` program (a filter chain that
  changes nothing) rather than a plain empty output, because only that kind
  can tell players how late the sound is, so they can hold the picture back.
  It plays into an inner output that `pw-cli` makes.
- Each speaker gets a carrier, another such program. It takes that speaker's
  channels from the inner output, holds them back by the speaker's delay, and
  plays them on the speaker.
- Most sound is only stereo, so the carriers of the centre, subwoofer and rear
  speakers also add some of the front sound. That is the fill.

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
import re
import signal
import statistics
import struct
import sys
import wave
from pathlib import Path

log = logging.getLogger("nokaze.surround")

SINK = "soiree_surround"            # the output apps play to
INNER = "soiree_inner"              # where it plays on to, and where the speakers' carriers listen
DOOR = "soiree_surround_out"        # the part of the output that plays into the inner one
ORDER = ["FL", "FR", "FC", "LFE", "RL", "RR"]
STEP_FRAMES = 256                   # the sound system's step while surround is on: 5.3 ms at 48 kHz. Carriers can
                                    # start a step or two apart from each other, so a small step keeps that unheard.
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
    for s in speakers:
        if carries_sub(s):              # a subwoofer wired to this speaker: it plays the subwoofer's channel as well
            if "LFE" in taken:
                raise Problem("Two speakers are in the same place: subwoofer.")
            taken["LFE"] = s["sink"]
    if speakers and not {"FL", "FR"} <= set(taken):
        raise Problem("The front needs both sides: one speaker for left and right, or one for each.")


def carries_sub(speaker: dict) -> bool:
    """Whether a subwoofer is plugged into this speaker, so the subwoofer's channel goes to it too."""
    return bool(speaker.get("sub")) and "LFE" not in ROLES[speaker["role"]]["take"]


def layout(speakers: list[dict]) -> list[str]:
    """The channels the speakers cover together, in the usual order."""
    have = {c for s in speakers for c in ROLES[s["role"]]["take"]} | ({"LFE"} if any(carries_sub(s) for s in speakers) else set())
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
# channels. Left alone, only the front speakers would play. So the other speakers also get
# some of the two front channels.
FILLS = {
    "effect": {"name": "Surround effect", "same": 0.6, "other": -0.4, "delay": 0.012, "middle": 0.5},
    "same": {"name": "Same on every speaker", "same": 1.0, "other": 0.0, "delay": 0.0, "middle": 0.5},
    "off": {"name": "Front only"},
}


HEAD = """context.properties = { log.level = 0 }
context.spa-libs = { audio.convert.* = audioconvert/libspa-audioconvert  support.* = support/libspa-support }
context.modules = [
    { name = libpipewire-module-rt flags = [ ifexists nofail ] }
    { name = libpipewire-module-protocol-native }
    { name = libpipewire-module-client-node }
    { name = libpipewire-module-adapter }
"""


# Sound character: how the whole set sounds, to taste. Three tone controls, the same on every speaker: the low
# notes, the range where speech is understood, and the highs. Each profile keeps its own (see core.py). It is
# separate from room correction, which makes the speakers right for the room and is the same for everybody.
TONE = (("bass", "bq_lowshelf", 120.0, 0.7), ("voices", "bq_peaking", 2200.0, 0.8), ("treble", "bq_highshelf", 7000.0, 0.7))
MOST_TONE = 6                       # dB up or down, at most
CHARACTERS = {
    "natural": ("Natural", "As the show or the music was made.", (0, 0, 0)),
    "warm": ("Warm", "Fuller low notes and softer highs. Easy to listen to for a long evening.", (3, 0, -2)),
    "crisp": ("Crisp", "More sparkle and detail at the top.", (0, 1, 3)),
    "cinema": ("Cinema", "Deeper bass and a little more sparkle, for films and games.", (4, 0, 2)),
    "voices": ("Clear voices", "Speech stands out from music and effects.", (-3, 3, 0)),
    "night": ("Late night", "Much less bass, so less of it goes through walls. Voices stay clear.", (-6, 2, 0)),
}


def clean_tone(values) -> list[int]:
    """Bass, voices, treble in whole dB, each within what is allowed."""
    try:
        got = [int(round(float(v))) for v in list(values)[:3]]
    except (TypeError, ValueError):
        got = []
    got += [0] * (3 - len(got))
    return [max(-MOST_TONE, min(MOST_TONE, v)) for v in got]


def character(setting: dict | None) -> tuple:
    """(bass, voices, treble) in dB for a profile's setting: {"character": one of CHARACTERS or "custom", "custom": [..]}."""
    setting = setting or {}
    if setting.get("character") == "custom":
        return tuple(clean_tone(setting.get("custom") or []))
    return tuple(CHARACTERS.get(setting.get("character"), CHARACTERS["natural"])[2])


def tone_controls(tone) -> list[tuple[str, float]]:
    """What the tone controls inside a carrier are set to, by name. First everything a little quieter, by as much
    as the strongest lift, so that nothing is pushed past full scale."""
    tone = clean_tone(tone)
    room = 10 ** (-max([0] + tone) / 20)
    return [(f"tone{side}:Gain 1", round(room, 4)) for side in "LR"] + \
           [(f"tone{side}{name}:Gain", float(gain)) for side in "LR" for (name, _, _, _), gain in zip(TONE, tone)]


EQ_SLOTS = 6                        # room-correction filters a carrier has room for (tone.MOST_FILTERS)


def carrier_parts(number: int, speaker: dict, channels: list[str], mode: str, eq: bool = True, tone=(0, 0, 0)) -> tuple[str, dict[str, float]]:
    """The small program that feeds one speaker, in two parts: its settings with every knob at rest, and what each
    knob is set to. The settings only depend on where the speaker stands, so they stay the same for as long as
    it stands there. Everything that changes in use is a knob that can be turned while the speaker goes on
    playing: its delay, the fill, room correction, the sound character. Starting a speaker's program again makes
    a gap in the sound and can shift its timing by a few ms, so that is kept for when there is no other way."""
    take = ROLES[speaker["role"]]["take"]
    how = FILLS.get(mode) or FILLS["effect"]
    filling = "same" in how                             # not with "Front only", and not while a test sound plays
    can_fill = {"FL", "FR"} <= set(channels) and not {"FL", "FR"} & set(take)
    # A subwoofer wired to this speaker takes the low notes out of whatever the speaker plays, so ordinary sound needs
    # nothing extra. Only the subwoofer channel of real surround sound has to be added to the speaker's sound.
    bass = carries_sub(speaker) and "LFE" in channels
    needs = list(take) + (["FL", "FR"] if can_fill else []) + (["LFE"] if bass else [])
    nodes = ['{ type = builtin name = in%s label = copy }' % c for c in needs]
    links: list[str] = []
    knobs: dict[str, float] = {}

    def knob(name, value, rest):
        """A place in the settings for a value that can be changed later. At rest it holds `rest`."""
        knobs[name] = round(float(value), 4)
        return "%.4f" % rest

    def mix(name, *parts):
        """A node that adds its parts up. Each part is (where it comes from, how loud); a loudness given as
        (value, rest) is a knob."""
        gains = " ".join('"Gain %d" = %s' % (n + 1, knob(f"{name}:Gain {n + 1}", *gain) if isinstance(gain, tuple) else "%.4f" % gain)
                         for n, (_, gain) in enumerate(parts))
        nodes.append('{ type = builtin name = %s label = mixer control = { %s } }' % (name, gains))
        links.extend('{ output = "%s" input = "%s:In %d" }' % (source, name, n + 1) for n, (source, _) in enumerate(parts))

    def late(name, source, seconds):
        nodes.append('{ type = builtin name = %s label = delay config = { "max-delay" = 2 } control = { "Delay (s)" = %s } }'
                     % (name, knob(f"{name}:Delay (s)", seconds, 0.0)))
        links.append('{ output = "%s" input = "%s:In" }' % (source, name))

    middle = how["middle"] if filling else 0.0
    for c in take:
        parts = [(f"in{c}:Out", 1.0)]
        if can_fill and c in ("RL", "RR"):
            same, other = (how["same"], how["other"]) if filling else (0.0, 0.0)
            mix("fill" + c, ("inFL:Out", (same if c == "RL" else other, 0.0)), ("inFR:Out", (other if c == "RL" else same, 0.0)))
            late("wait" + c, f"fill{c}:Out", how["delay"] if filling else 0.0)
            parts.append((f"wait{c}:Out", 1.0))
        elif can_fill and c == "LFE":
            mix("fillLFE", ("inFL:Out", (middle, 0.0)), ("inFR:Out", (middle, 0.0)))
            nodes.append('{ type = builtin name = low label = bq_lowpass control = { "Freq" = 120.0 "Q" = 0.707 } }')
            links.append('{ output = "fillLFE:Out" input = "low:In" }')
            parts.append(("low:Out", 1.0))
        elif can_fill:
            parts += [("inFL:Out", (middle, 0.0)), ("inFR:Out", (middle, 0.0))]
        if bass:
            parts.append(("inLFE:Out", 0.7))
        mix("sum" + c, *parts)
    seconds = max(0, min(MAX_DELAY_MS, int(speaker.get("delay_ms", 0)))) / 1000
    sides = take[::-1] if speaker.get("swap") else take       # a stereo pair whose two speakers stand the other way round
    late("outL", f"sum{sides[0]}:Out", seconds)         # a speaker with one channel plays it on both of its sides
    late("outR", f"sum{sides[-1]}:Out", seconds)
    ends = {"L": "outL:Out", "R": "outR:Out"}
    # Room correction: a few gentle filters, the same on both sides. First a little quieter, by as much as the
    # strongest lift, so that a filter that lifts can't push past full scale.
    filters = [f for f in speaker.get("eq") or [] if len(f) == 3][:EQ_SLOTS] if eq else []
    room = max([0.0] + [max(-12.0, min(6.0, float(g))) for _, _, g in filters])
    set_to = dict(tone_controls(tone))                  # the sound character, after it
    for side in "LR":
        mix("room" + side, (ends[side], (10 ** (-room / 20), 1.0)))
        ends[side] = f"room{side}:Out"
        for n in range(EQ_SLOTS):
            pitch, sharp, gain = filters[n] if n < len(filters) else (1000.0, 1.0, 0.0)
            name = f"eq{side}{n}"
            nodes.append('{ type = builtin name = %s label = bq_peaking control = { "Freq" = %s "Q" = %s "Gain" = %s } }' % (
                name, knob(f"{name}:Freq", max(20.0, min(20000.0, float(pitch))), 1000.0), knob(f"{name}:Q", max(0.3, min(10.0, float(sharp))), 1.0),
                knob(f"{name}:Gain", max(-12.0, min(6.0, float(gain))), 0.0)))
            links.append('{ output = "%s" input = "%s:In" }' % (ends[side], name))
            ends[side] = f"{name}:Out"
        mix("tone" + side, (ends[side], (set_to[f"tone{side}:Gain 1"], 1.0)))
        ends[side] = f"tone{side}:Out"
        for name, kind, pitch, sharp in TONE:
            nodes.append('{ type = builtin name = tone%s%s label = %s control = { "Freq" = %.1f "Q" = %.2f "Gain" = %s } }'
                         % (side, name, kind, pitch, sharp, knob(f"tone{side}{name}:Gain", set_to[f"tone{side}{name}:Gain"], 0.0)))
            links.append('{ output = "%s" input = "tone%s%s:In" }' % (ends[side], side, name))
            ends[side] = f"tone{side}{name}:Out"
    return HEAD + """    { name = libpipewire-module-filter-chain
      args = {
        node.description = "Surround speaker %d"
        filter.graph = {
          nodes = [
            %s
          ]
          links = [
            %s
          ]
          inputs = [ %s ]
          outputs = [ "%s" "%s" ]
        }
        capture.props = { node.name = "soiree_take_%d" target.object = "%s" stream.capture.sink = true audio.position = [ %s ] stream.dont-remix = true node.dont-fallback = true node.dont-reconnect = true }
        playback.props = { node.name = "soiree_give_%d" target.object = %s audio.position = [ FL FR ] node.dont-fallback = true node.dont-reconnect = true }
      }
    }
]
""" % (number, "\n            ".join(nodes), "\n            ".join(links), " ".join(f'"in{c}:In"' for c in needs), ends["L"], ends["R"],
       number, INNER, " ".join(needs), number, json.dumps(speaker["sink"])), knobs


def with_knobs(settings: str, knobs: dict[str, float]) -> str:
    """The settings with every knob already turned to its place, for starting a speaker's program."""
    for name, value in knobs.items():
        node, control = name.split(":", 1)
        head = settings.index("name = %s " % node)
        at = settings.index('"%s" = ' % control, head) + len(control) + 5
        end = min(i for i in (settings.find(" ", at), settings.find("}", at)) if i >= 0)
        settings = settings[:at] + "%.4f" % value + settings[end:]
    return settings


def carrier_config(number: int, speaker: dict, channels: list[str], mode: str, eq: bool = True, tone=(0, 0, 0)) -> str:
    """What a speaker's program is started with: its settings, with every knob turned to its place."""
    return with_knobs(*carrier_parts(number, speaker, channels, mode, eq, tone))


def output_config(channels: list[str]) -> str:
    """Settings for the program that is the "Surround sound" output."""
    places = " ".join(channels)
    return HEAD + """    { name = libpipewire-module-filter-chain
      args = {
        filter.graph = {
          nodes = [ %s ]
          inputs = [ %s ]
          outputs = [ %s ]
        }
        capture.props = { node.name = "%s" node.description = "Surround sound" media.class = Audio/Sink audio.position = [ %s ] }
        playback.props = { node.name = "%s" target.object = "%s" audio.position = [ %s ] stream.dont-remix = true node.dont-fallback = true node.dont-reconnect = true }
      }
    }
]
""" % (" ".join('{ type = builtin name = through%s label = copy }' % c for c in channels), " ".join(f'"through{c}:In"' for c in channels),
       " ".join(f'"through{c}:Out"' for c in channels), SINK, places, DOOR, INNER, places)


def inner_props(channels: list[str]) -> str:
    return ('{ factory.name=support.null-audio-sink node.name="%s" node.description="Surround sound, inner" media.class=Audio/Sink '
            "audio.position=[ %s ] priority.session=0 object.linger=true }" % (INNER, " ".join(channels)))


def things(dump: str) -> list[dict] | None:
    """Everything a `pw-dump` lists, or None when it can't be read. When something changes while
    it is being written, `pw-dump` adds a second list with what changed: that is folded in."""
    found: dict = {}
    text, at, decoder = dump.strip(), 0, json.JSONDecoder()
    try:
        while at < len(text):
            part, at = decoder.raw_decode(text, at)
            while at < len(text) and text[at].isspace():
                at += 1
            for o in part:
                if o.get("info") is None and o["id"] in found and len(o) <= 2:
                    del found[o["id"]]                  # it went away
                else:
                    found[o["id"]] = o
    except (ValueError, TypeError, AttributeError, KeyError):
        if not found:
            return None
    return list(found.values()) if text else None


def real_sinks(dump: str) -> list[dict]:
    """The sound outputs a `pw-dump` lists, without Soirée's own."""
    objects = things(dump)
    if objects is None:
        return []
    found = []
    for o in objects:
        props = (o.get("info") or {}).get("props") or {}
        name = props.get("node.name")
        if props.get("media.class") != "Audio/Sink" or not name or name.startswith("soiree_"):
            continue
        found.append({"id": o["id"], "sink": name, "label": props.get("node.description") or props.get("node.nick") or name,
                      "bluetooth": props.get("device.api") == "bluez5" or name.startswith("bluez_output")})
    return sorted(found, key=lambda s: (s["bluetooth"], s["label"].lower()))


def own(dump: str, name: str = SINK) -> dict | None:
    """One of Soirée's own parts of the sound system, if it is there: its number and channels."""
    objects = things(dump)
    if objects is None:
        return None
    for o in objects:
        props = (o.get("info") or {}).get("props") or {}
        if props.get("node.name") == name:
            return {"id": o["id"], "channels": [c for c in str(props.get("audio.position", "")).strip("[] ").replace(",", " ").split() if c]}
    return None


KNOBS_AT_ONCE = 10                  # one command takes in about 24 knobs and silently none of a longer list: stay well below


def knob_values(dump: str, name: str) -> dict[str, float]:
    """What the knobs of one of Soirée's programs are set to now, as the sound system reports them."""
    found: dict[str, float] = {}
    for o in things(dump) or []:
        info = o.get("info") or {}
        if (info.get("props") or {}).get("node.name") != name:
            continue
        for part in (info.get("params") or {}).get("Props") or []:
            listed = part.get("params") or []
            for key, value in zip(listed[::2], listed[1::2]):
                if isinstance(key, str) and ":" in key and isinstance(value, (int, float)) and not isinstance(value, bool):
                    found[key] = float(value)
    return found


def own_sink(dump: str) -> dict | None:
    return own(dump, SINK)


def said_late(dump: str, step_ms: float = STEP_FRAMES / RATE * 1000) -> dict[str, int]:
    """How late each output says it plays, in ms. Bluetooth speakers tell the sound system
    roughly how slow they are; outputs that say nothing count as 0."""
    objects = things(dump)
    if objects is None:
        return {}
    names = {o["id"]: ((o.get("info") or {}).get("props") or {}).get("node.name") for o in objects}
    out: dict[str, int] = {}
    for o in objects:
        info = o.get("info") or {}
        props = info.get("props") or {}
        node = names.get(props.get("node.id"))
        if not node or not str(o.get("type", "")).endswith("Port") or not str(props.get("port.name", "")).startswith("playback_"):
            continue
        for l in (info.get("params") or {}).get("Latency") or []:
            if str(l.get("direction", "")).lower() == "input":
                ms = l.get("maxNs", 0) / 1e6 + l.get("maxRate", 0) / (RATE / 1000) + l.get("maxQuantum", 0) * step_ms
                out[node] = max(out.get(node, 0), round(ms))
    return out


def lateness_now(plan: dict, said: dict[str, int]) -> int:
    """How late the sound is against the picture. Once the owner or the microphone has set it,
    that stands. Until then it is what the front speakers say about themselves."""
    if plan.get("late_ms") is not None:
        return lateness(plan)
    front = [s for s in plan.get("speakers") or [] if {"FL", "FR"} & set(ROLES[s["role"]]["take"])]
    return max((int(s.get("delay_ms", 0)) + said.get(s["sink"], 0) for s in front), default=0)


# --- Test sounds ---------------------------------------------------------------

def _write(path: Path, channels: int, frames: list[list[int]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack(f"<{channels}h", *f) for f in frames))
    return path


WAV_BITS = {"FL": 0x1, "FR": 0x2, "FC": 0x4, "LFE": 0x8, "RL": 0x10, "RR": 0x20}      # a sound file's own way to say which channel is which


def named(path: Path, names: list[str]) -> Path:
    """Writes into a sound file's head which channel is which. The player then needs no list of
    channel names, which older versions of it refuse when a subwoofer is among them."""
    with wave.open(str(path)) as w:
        rate, width, data = w.getframerate(), w.getsampwidth(), w.readframes(w.getnframes())
    count = len(names)
    head = struct.pack("<HHIIHHHHI16s", 0xFFFE, count, rate, rate * count * width, count * width, width * 8, 22, width * 8,
                       sum(WAV_BITS[c] for c in names), bytes.fromhex("0100000000001000800000aa00389b71"))
    body = b"WAVEfmt " + struct.pack("<I", len(head)) + head + b"data" + struct.pack("<I", len(data)) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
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


def music(path: Path) -> Path:
    """Ten seconds of calm music in stereo that loops: low notes, soft chords, a plucked tune and a light beat, so
    that bass, voices' range and highs can all be heard while choosing a sound character. Made here, so no
    recording has to come with the system."""
    if path.exists():
        return path
    beat, count = 0.625, 16                             # 96 beats a minute, four bars
    size = int(RATE * beat * count)
    left, right = array.array("d", bytes(8 * size)), array.array("d", bytes(8 * size))
    turn = 2 * math.pi / RATE

    def add(at, seconds, pitch, loud, fade, side=0.0, rise=0.005, rich=0.0):
        """One note. `side` from -1 (left) to 1 (right); `rich` adds the octave above."""
        start, length = int(at * RATE), int(seconds * RATE)
        a, b = loud * math.sqrt((1 - side) / 2), loud * math.sqrt((1 + side) / 2)
        for i in range(length):
            shape = min(1.0, i / (rise * RATE), (length - i) / (0.02 * RATE)) * math.exp(-i / (fade * RATE))
            v = shape * (math.sin(turn * pitch * i) + rich * math.sin(2 * turn * pitch * i))
            n = (start + i) % size                      # a note that runs past the end carries on at the start: it loops
            left[n] += a * v
            right[n] += b * v

    chords = ((55.0, (220.0, 261.63, 329.63, 392.0)), (43.65, (174.61, 220.0, 261.63, 329.63)),
              (65.41, (196.0, 261.63, 329.63, 392.0)), (49.0, (196.0, 246.94, 293.66, 392.0)))
    tune = (659.25, 783.99, 880.0, 1046.5, 880.0, 783.99, 659.25, 587.33)
    rng = random.Random(7)
    for bar, (root, notes) in enumerate(chords):
        at = bar * 4 * beat
        for hit, length in ((0, 1.6), (2.5, 0.8), (3, 0.5)):                   # the low notes
            add(at + hit * beat, length * beat, root, 0.30, 0.55, rich=0.35)
            add(at + hit * beat, length * beat, root * 2, 0.10, 0.4)
        for n, pitch in enumerate(notes):                                       # soft chords, spread from left to right
            add(at, 4 * beat, pitch, 0.055, 3.0, side=-0.6 + 0.4 * n, rise=0.25)
            add(at, 4 * beat, pitch * 1.003, 0.04, 3.0, side=0.6 - 0.4 * n, rise=0.25)
        for n in range(8):                                                      # a plucked tune, from side to side
            pitch = tune[(n + bar * 3) % len(tune)] * (2 if n % 4 == 3 else 1)
            add(at + n * beat / 2, 0.5, pitch, 0.085, 0.12, side=0.5 if n % 2 else -0.5, rich=0.2)
        for n in range(8):                                                      # a light beat: short breaths of hiss
            start, length, loud = int((at + n * beat / 2) * RATE), int(0.05 * RATE), 0.05 if n % 2 else 0.028
            last = 0.0
            for i in range(length):
                new = rng.uniform(-1, 1)
                v = loud * (new - last) * math.exp(-i / (0.012 * RATE))        # the difference of one value and the next: only highs
                last = new
                left[(start + i) % size] += v
                right[(start + i) % size] += v * (0.8 if n % 2 else 1.0)
    top = max(max(abs(v) for v in left), max(abs(v) for v in right)) or 1.0
    scale = 0.5 * 32767 / top                           # half of full scale: a lift of 6 dB still fits
    return _write(path, 2, [[int(l * scale), int(r * scale)] for l, r in zip(left, right)])


def rumble(path: Path, channels: int, sounding: list[int], seconds: float = 24) -> Path:
    """A low hum that comes and goes, for a subwoofer. Small speakers hardly play it."""
    frames = [[0] * channels for _ in range(int(RATE * seconds))]
    length, at = int(0.9 * RATE), 0.2
    while at + 1.0 < seconds:
        start = int(at * RATE)
        for i in range(length):
            fade = min(1, i / (0.08 * RATE), (length - i) / (0.08 * RATE))
            v = int(15000 * fade * math.sin(2 * math.pi * 55 * i / RATE))
            for c in sounding:
                frames[start + i][c] = v
        at += 1.5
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


def sweep(path: Path, channels: int, sounding: list[int]) -> Path:
    """One tone gliding from low to high, for hearing how a speaker sounds in the room. See tone.py."""
    from . import tone
    frames = [[0] * channels for _ in range(int(RATE * (tone.SWEEP_SECONDS + 0.2)))]
    for i in range(int(RATE * tone.SWEEP_SECONDS)):
        v = int(tone.sweep_value(i))
        for c in sounding:
            frames[i][c] = v
    return _write(path, channels, frames)


SOUNDS = {"click": click_track, "chime": chime, "hiss": hiss, "rumble": rumble}


# --- Timing with a microphone --------------------------------------------------
#
# A speaker plays short bursts of noise at uneven moments. One recording holds two things
# side by side: what was sent, and what the microphone heard. Sliding one along the other
# until the bursts line up gives how late that speaker is. The microphone's own slowness is
# the same for every speaker, so it drops out when speakers are compared.

PULSES = [0.30, 0.52, 0.93, 1.21, 1.77, 2.06, 2.64, 3.05, 3.31, 3.86, 4.15, 4.71, 4.93, 5.42]     # uneven, so only one shift lines them up
SURE = 2.0                          # how far the bursts must stand out from everything else the microphone hears
FARTHEST_MS = 1100                  # the most lateness that is looked for


NOTES = [1046.5, 1318.5, 1568.0, 1174.7, 1760.0, 1318.5, 1046.5, 1568.0, 1174.7, 1760.0, 1568.0, 1318.5, 1174.7, 1046.5]


def pulses(path: Path, channels: int, sounding: list[int], level: int = 20000) -> Path:
    """The sound a speaker plays to be timed: a short run of soft notes that each glide upwards, like drops
    of water. Pleasant to hear, and easy to find again in a noisy room: a gliding note looks like nothing else
    the room does, and no hum or hiss has its shape."""
    frames = [[0] * channels for _ in range(int(RATE * (PULSES[-1] + 0.4)))]
    length, glide_over, ring, soft_start = int(0.13 * RATE), 0.07 * RATE, 0.04 * RATE, 0.004 * RATE
    for at, pitch in zip(PULSES, NOTES):
        start, turn = int(at * RATE), 0.0
        for i in range(length):
            turn += 2 * math.pi * pitch * 1.5 ** min(1.0, i / glide_over) / RATE        # up by a fifth in 70 ms
            shape = min(1.0, i / soft_start, (length - i) / (0.01 * RATE)) * math.exp(-i / ring)
            v = int(level * shape * (0.8 * math.sin(turn) + 0.2 * math.sin(2 * turn)))
            for c in sounding:
                frames[start + i][c] = v
    return _write(path, channels, frames)


# When a Bluetooth speaker comes back, its lateness has usually changed. It is timed again with a short chime:
# the speaker that came back and one that stayed play at the same moment, each its own run of notes, and the
# microphone tells the two apart by their notes. Two and a half seconds, and it needs no silence around it.
CHIME = {"came": ([0.20, 0.42, 0.83, 1.11, 1.67, 1.96], [1046.5, 1318.5, 1568.0, 1318.5, 1046.5, 1568.0]),
         "stayed": ([0.31, 0.62, 0.97, 1.36, 1.81, 2.10], [1174.7, 1480.0, 1760.0, 1480.0, 1174.7, 1760.0])}


def chime_pair(path: Path, channels: int, came: list[int], stayed: list[int], level: int = 16000) -> Path:
    """The chime for timing one speaker against another: `came` and `stayed` are the channels of the two."""
    frames = [[0] * channels for _ in range(int(RATE * 2.5))]
    length, glide_over, ring, soft_start = int(0.13 * RATE), 0.07 * RATE, 0.04 * RATE, 0.004 * RATE
    # The one that came back plays notes that glide up, the one that stayed notes that glide down. A note gliding
    # up from another pitch is the same note a moment later, and would pass for it; one gliding down never does.
    for sounding, (times, notes), up in ((came, CHIME["came"], True), (stayed, CHIME["stayed"], False)):
        for at, pitch in zip(times, notes):
            start, turn = int(at * RATE), 0.0
            for i in range(length):
                along = min(1.0, i / glide_over)
                turn += 2 * math.pi * pitch * 1.5 ** (along if up else 1.0 - along) / RATE
                shape = min(1.0, i / soft_start, (length - i) / (0.01 * RATE)) * math.exp(-i / ring)
                v = int(level * shape * (0.8 * math.sin(turn) + 0.2 * math.sin(2 * turn)))
                for c in sounding:
                    frames[start + i][c] = v
    return _write(path, channels, frames)


def rejoin(speakers: list[dict], late_ms: int | None, sink: str, own_ms: float, stayed_ms: float) -> tuple[list[dict], int | None, int]:
    """New delays after a speaker that came back was heard `own_ms` late, next to one that stayed and was heard
    `stayed_ms` late (both with their present delays). Only the one that came back moves, unless it has become
    the slowest of all: then everyone else waits a little more. Gives the speakers, how late the sound then is
    against the picture, and by how much the speaker was moved."""
    out = [dict(s) for s in speakers]
    mine = next(s for s in out if s["sink"] == sink)
    move = int(round(stayed_ms - own_ms))
    mine["delay_ms"] = int(mine.get("delay_ms", 0)) + move
    low = min(int(s.get("delay_ms", 0)) for s in out)      # below zero: it can't be hurried, so the others are held back. Above: nobody needs to wait that long.
    for s in out:
        s["delay_ms"] = max(0, min(MAX_DELAY_MS, int(s.get("delay_ms", 0)) - low))
    return out, (max(0, min(500, late_ms - low)) if late_ms is not None else None), move


def loudness(samples, sharp: bool = False) -> list[int]:
    """How loud it is in each millisecond. `sharp` listens only to the hiss in the sound, which the
    test bursts are full of and a room's hum and rumble are not."""
    step = RATE // 1000
    if sharp:
        samples = [b - a for a, b in zip(samples, samples[1:])]
    return [sum(map(abs, samples[i:i + step])) for i in range(0, len(samples) - step + 1, step)]


def arrival(sent, heard, farthest_ms: int = FARTHEST_MS, full: int = 32768) -> tuple[int, float] | None:
    """How many ms after `sent` the same notes show up in `heard`, and how sure that is (SURE and up
    is trustworthy). None when one of them is silent. `full` is the largest value a sample can have."""
    try:
        import numpy as np
    except ImportError:
        return arrival_by_loudness(sent, heard, farthest_ms, full)
    sent, heard = np.asarray(sent, dtype=np.float64), np.asarray(heard, dtype=np.float64)
    if not len(sent) or not len(heard) or np.max(np.abs(sent)) < full * 0.0005 or np.max(np.abs(heard)) == 0:
        return None
    # Two ways of looking. Note by note is the one that holds up with real speakers and microphones: each runs on
    # a clock of its own, so over the five seconds of notes the sound slides against what was sent by a
    # millisecond or so, and a Bluetooth speaker's lateness wobbles by more. All at once is the more sensitive
    # one when nothing slides, so it still gets a say when note by note isn't sure.
    by_note, at_once = arrival_note_by_note(sent, heard, farthest_ms, np), arrival_at_once(sent, heard, farthest_ms, np)
    if by_note and by_note[1] >= SURE:
        return by_note
    found = [g for g in (at_once, by_note) if g]
    return max(found, key=lambda g: g[1]) if found else None


def note_spans(sent, np) -> list[tuple[int, int]]:
    """Where each note begins and ends in what was sent."""
    width = int(0.005 * RATE)
    smooth = np.convolve(np.abs(sent), np.ones(width) / width, "same")
    on = smooth > 0.05 * smooth.max()
    edges = np.flatnonzero(np.diff(np.concatenate(([0], on.astype(np.int8), [0]))))
    spans: list[list[int]] = []
    for a, b in zip(edges[::2], edges[1::2]):
        if spans and a - spans[-1][1] < int(0.02 * RATE):
            spans[-1][1] = int(b)
        else:
            spans.append([int(a), int(b)])
    return [(max(0, a - width), min(len(sent), b + width)) for a, b in spans if b - a >= int(0.02 * RATE)]


def arrival_note_by_note(sent, heard, farthest_ms: int, np) -> tuple[int, float] | None:
    """Looks for every note by itself and adds up how clearly each was found at every lateness, allowing each
    note a couple of ms of its own. The answer is the lateness most notes agree on."""
    spans = note_spans(sent, np)
    if len(spans) < 3:
        return None
    size = 1 << int(np.ceil(np.log2(len(sent) + len(heard))))
    b = np.fft.rfft(heard - np.mean(heard), size)
    band = np.clip((np.fft.rfftfreq(size, 1 / RATE) - 200) / 200, 0, 1)         # a room's hum and rumble are left out
    far, half = int(farthest_ms * RATE / 1000), int(0.002 * RATE)
    each, total = [], np.zeros(far)
    for start, end in spans:
        note = np.zeros(size)
        note[start:end] = sent[start:end]
        a = np.fft.rfft(note)
        power = np.abs(a) ** 2
        one = np.zeros(size, dtype=np.complex128)
        one[:size // 2 + 1] = 2 * np.conj(a) * b * band / (power + 0.05 * np.max(power))
        found = np.abs(np.fft.ifft(one))[:far + half]                            # how clearly this note shows up at every lateness
        each.append(found[:far])
        run = np.cumsum(np.concatenate((np.full(half, found[0]), found)))
        total += (run[2 * half:2 * half + far] - run[:far]) / (2 * half)           # the same, 2 ms either way
    top, middle = float(np.max(total)), float(np.median(total))
    spread = 1.4826 * float(np.median(np.abs(total - middle))) + 1e-12
    if top <= middle:
        return None
    first = int(np.argmax(total >= middle + 0.6 * (top - middle)))               # the first arrival, not a louder echo after it
    low, high = max(0, first - int(0.003 * RATE)), min(far, first + int(0.005 * RATE))
    peaks = [(int(np.argmax(found[low:high])) + low, float(np.max(found[low:high]))) for found in each]
    best = max(height for _, height in peaks)
    agreed = float(np.median([at for at, height in peaks if height >= 0.4 * best]))
    sure = (top - middle) / spread / 6.0                                         # twelve times the usual wobble is sure
    # One click in the room looks like one note. So several notes must show up there, each clear of its own noise.
    there = sum(1 for (_, height), found in zip(peaks, each) if height >= 0.4 * best and height >= 4 * float(np.median(found)))
    real = there >= max(3, len(spans) // 3) and stands_alone(total - middle, first, np)
    return int(round(agreed * 1000 / RATE)), sure if real else min(sure, 0.9)


def stands_alone(found, at: int, np) -> bool:
    """Whether the spike at `at` is the only one of its size. The notes as sent line up at one lateness only. A
    click or a bump against the microphone shows up once for every note instead, as a row of equal spikes."""
    near = int(0.05 * RATE)                                                       # echoes right behind it belong to it
    rest = np.concatenate((found[:max(0, at - near)], found[at + near:]))
    return not len(rest) or float(np.max(found[max(0, at - near):at + near])) >= 2.0 * float(np.max(rest))


def arrival_at_once(sent, heard, farthest_ms: int, np, check: bool = True) -> tuple[int, float] | None:
    """Looks for the whole run of notes as one sound. Every note adds to the same spike, so the notes are found
    even when each one is far quieter than the room, as long as nothing slid meanwhile."""
    size = 1 << int(np.ceil(np.log2(len(sent) + len(heard))))
    a, b = np.fft.rfft(sent, size), np.fft.rfft(heard - np.mean(heard), size)
    power = np.abs(a) ** 2
    freq = np.fft.rfftfreq(size, 1 / RATE)
    band = np.clip((freq - 200) / 200, 0, 1)                    # a room's hum and rumble are left out
    answer = np.fft.irfft(np.conj(a) * b * band / (power + 0.05 * np.max(power)), size)
    spectrum = np.fft.fft(answer)
    spectrum[1:size // 2] *= 2
    spectrum[size // 2 + 1:] = 0
    strong = np.abs(np.fft.ifft(spectrum))[:int(farthest_ms * RATE / 1000)]
    top = float(np.max(strong))
    if top <= 0:
        return None
    first = int(np.argmax(strong >= 0.6 * top))                 # the first arrival, not a louder echo after it
    first += int(np.argmax(strong[first:first + int(0.002 * RATE)]))
    sure = top / (float(np.median(strong)) + 1e-12) / 4.0
    real = stands_alone(strong, first, np)
    spans = note_spans(sent, np) if check and real and sure >= SURE else []
    if len(spans) >= 4:
        # One click in the room looks like one note. So every other note, and the notes between them, must each
        # be found at this same lateness by themselves.
        for part in (spans[0::2], spans[1::2]):
            some = np.zeros(len(sent))
            for start, end in part:
                some[start:end] = sent[start:end]
            half = arrival_at_once(some, heard, farthest_ms, np, check=False)
            if not half or abs(half[0] - round(first * 1000 / RATE)) > 3:
                real = False
    return int(round(first * 1000 / RATE)), sure if real else min(sure, 0.9)


def arrival_by_loudness(sent, heard, farthest_ms: int = FARTHEST_MS, full: int = 32768) -> tuple[int, float] | None:
    """The same answer without numpy, from how loud it is moment by moment. Less sensitive.

    It listens in two ways. The sensitive one finds notes that are far quieter than the room's own
    noise; the exact one gives the millisecond when the notes are clear."""
    a = loudness(sent)
    top = max(a, default=0)
    if top < full * (RATE // 1000) * 0.0005:      # what was sent is clean, so it may be very quiet: a low volume is fine
        return None
    b = loudness(heard, sharp=True)
    if len(b) < 200 or max(b) == 0:
        return None
    # Sensitive: for every possible lateness, add up how loud the microphone was over all the moments a burst
    # was being sent. Fourteen bursts together stand out where a single one is lost in the noise.
    floor = statistics.median(b)
    above = [v - floor for v in b]
    during = [i for i, v in enumerate(a) if v > top * 0.25]
    lags = range(min(farthest_ms, len(above) - during[-1] - 1))
    if len(lags) < 200:
        return None
    sums = [sum(above[i + lag] for i in during) for lag in lags]
    best = max(lags, key=sums.__getitem__)
    rest = [v for lag, v in enumerate(sums) if abs(lag - best) > 70]
    if sums[best] <= 0 or len(rest) < 50:
        return None
    sure = (sums[best] - statistics.fmean(rest)) / (statistics.pstdev(rest) or 1e-9) / 2.5     # five times the usual wobble is sure
    near = [lag for lag in lags if abs(lag - best) <= 30 and sums[lag] >= sums[best] * 0.6]
    rough = sum(lag * sums[lag] for lag in near) / sum(sums[lag] for lag in near)
    # Exact: line up the moments where the sound jumps up, the start of each burst.
    rise_a = [max(0, a[i] - a[i - 2]) for i in range(2, len(a))]
    rise_b = [max(0, b[i] - b[i - 2]) for i in range(2, len(b))]
    marks = [(i, v) for i, v in enumerate(rise_a) if v > max(rise_a) * 0.25]
    scores = [sum(v * rise_b[i + lag] for i, v in marks if i + lag < len(rise_b)) for lag in lags]
    fine = max(lags, key=scores.__getitem__)
    other = max((v for lag, v in enumerate(scores) if abs(lag - fine) > 40), default=0)
    clear = scores[fine] / other if other else 99.0
    if clear >= SURE and abs(fine - rough) <= 20:
        return fine, max(clear, sure)
    return round(rough), sure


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


def playing(dump: str) -> bool:
    """Whether an app is playing sound right now. Soirée's own carriers and test sounds don't count."""
    for o in things(dump) or []:
        info = o.get("info") or {}
        props = info.get("props") or {}
        if (props.get("media.class") == "Stream/Output/Audio" and info.get("state") == "running"
                and not str(props.get("node.name", "")).startswith("soiree_")):
            return True
    return False


def moved(old: list[dict], new: list[dict], least_ms: int = 8) -> dict[str, int]:
    """Which speakers a fresh measurement would move, and by how many ms. Nothing when every
    change is smaller than can be heard: then the timing is left alone."""
    was = {s["sink"]: int(s.get("delay_ms", 0)) for s in old}
    changes = {s["sink"]: int(s.get("delay_ms", 0)) - was.get(s["sink"], 0) for s in new}
    return {k: v for k, v in changes.items() if v} if any(abs(v) >= least_ms for v in changes.values()) else {}


TOO_MUCH_NOISE = 0.12               # a sweep with other noise over more of it than this share is played again (see tone.py)
MS_PER_METRE = 1000 / 343           # sound takes about 2.9 ms for every metre


def seat_ms(mic: dict | None) -> float:
    """How long sound takes from the TV to the seat, when the microphone stands by the TV. 0 when it is at the seat."""
    if not mic or mic.get("where") != "front":
        return 0.0
    return max(0.5, min(12.0, float(mic.get("distance_m") or 2.5))) * MS_PER_METRE


def at_seat(heard: dict[str, int], speakers: list[dict], mic: dict | None) -> dict[str, int]:
    """What a microphone by the TV heard, as it is at the seat. Up there the front speakers are heard too
    early and the rear ones too late, each by the time sound takes from the TV to the seat."""
    way = seat_ms(mic)
    if not way:
        return dict(heard)
    rear = {s["sink"] for s in speakers if {"RL", "RR"} & set(ROLES[s["role"]]["take"])}
    return {sink: int(round(ms - way if sink in rear else ms + way)) for sink, ms in heard.items()}


def bluetooth_address(sink: str) -> str | None:
    """The Bluetooth address of a speaker, read from its name in the sound system. None for other outputs."""
    found = re.match(r"bluez_output\.((?:[0-9A-Fa-f]{2}_){5}[0-9A-Fa-f]{2})", sink)
    return found.group(1).replace("_", ":").upper() if found else None


def microphones(dump: str) -> list[dict]:
    """The microphones a `pw-dump` lists."""
    objects = things(dump)
    if objects is None:
        return []
    found = []
    for o in objects:
        props = (o.get("info") or {}).get("props") or {}
        name = props.get("node.name")
        if props.get("media.class") != "Audio/Source" or not name or name.startswith("soiree_"):
            continue
        if props.get("device.api") == "bluez5" or name.startswith("bluez_"):
            continue                    # a Bluetooth speaker's own microphone: using it turns that speaker into a phone headset
        if True:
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
        self.folder = Path(folder)          # where test sounds and carrier settings are written
        self.loops: dict[str, tuple] = {}         # one carrier per speaker: (its program, its settings, what its knobs are set to)
        self.tone = (0, 0, 0)                     # the sound character of whoever is watching: bass, voices, treble in dB
        self.heard_level = 0.0                    # how loud the microphone's last recording of timing notes was, 1 is full
        self.sampling = False                     # the piece of music for hearing a sound character is playing
        self.live = True                          # whether a carrier's knobs are turned while it plays, rather than starting it again
        self.restarts = 0                         # how often a speaker's program had to be started (again), for the checks
        self.active = False                 # whether the surround output is the one apps use now
        self.player: asyncio.Task | None = None
        self.present: list[dict] = []
        self.mics: list[dict] = []
        self.numbers: dict[str, int] = {}
        self.volumes: dict[str, tuple] = {}
        self.plan: dict | None = None
        self.output: asyncio.subprocess.Process | None = None      # the program that is the "Surround sound" output
        self.late_set: int | None = None    # how late players were last told the sound is, in ms
        self.testing = False                # a test sound is playing: nothing is added to it
        self.flat = False                   # the speakers are being measured: they play without their room correction
        self.lock = asyncio.Lock()          # one change to the sound system at a time

    async def look(self) -> str:
        """Reads the sound system's state. Gives "" when it can't be read; what was known before then stands."""
        for _ in range(3):
            code, out = await self.run("pw-dump", timeout=8)
            if code == 0 and things(out) is not None:
                self.present, self.mics = real_sinks(out), microphones(out)
                return out
            await asyncio.sleep(0.3)
        return ""

    async def keep(self, plan: dict | None) -> None:
        async with self.lock:
            await self._keep(plan)

    async def _keep(self, plan: dict | None) -> None:
        self.plan = plan
        dump = await self.look()
        if not dump:
            return                          # the sound system gave no answer: leave everything as it is, the next round looks again
        speakers = (plan or {}).get("speakers") or []
        here = {s["sink"] for s in self.present}
        if not plan or not plan.get("on") or not ready(speakers, here):
            await self.stand_down(dump)
            return
        channels = layout(speakers)
        mine, inner = own_sink(dump), own(dump, INNER)
        if (mine and mine["channels"] != channels) or (inner and inner["channels"] != channels):      # other places: start afresh
            await self.stop_loops()
            await self.stop_output()
            if inner:
                await self.run("pw-cli", "destroy", str(inner["id"]), timeout=6)
            mine = inner = None
            self.active = False
        if not inner:
            await self.run("pw-cli", "create-node", "adapter", inner_props(channels), timeout=6)
            inner = own(await self.look(), INNER)
            if not inner:
                log.warning("The inner surround output could not be made.")
                return
            await self.run("wpctl", "set-volume", str(inner["id"]), "1.0", timeout=6)
        if not mine or not self.output or self.output.returncode is not None:
            await self.stop_output()
            path = self.folder / "output.conf"
            self.folder.mkdir(parents=True, exist_ok=True)
            path.write_text(output_config(channels))
            self.output = await asyncio.create_subprocess_exec("pipewire", "-c", str(path), stdout=asyncio.subprocess.DEVNULL,
                                                               stderr=asyncio.subprocess.DEVNULL)
            for _ in range(20):
                await asyncio.sleep(0.25)
                dump = await self.look()
                mine = own_sink(dump)
                if mine:
                    break
            else:
                log.warning("The surround output could not be made.")
                return
            self.active, self.late_set = False, None
        if not self.active:
            await self.run("pw-metadata", "-n", "settings", "0", "clock.force-quantum", str(STEP_FRAMES), timeout=6)
            await self.run("wpctl", "set-default", str(mine["id"]), timeout=6)
            self.active = True
        late, door = lateness_now(plan, said_late(dump)), own(dump, DOOR)
        if door and late != self.late_set:      # tells players how late the sound is, so they can hold the picture back
            await self.run("pw-cli", "set-param", str(door["id"]), "ProcessLatency", "{ ns = %d }" % (late * 1_000_000), timeout=6)
            self.late_set = late
        ids = {s["sink"]: s["id"] for s in self.present}
        mode = "off" if self.testing else plan.get("fill") or "effect"
        self.folder.mkdir(parents=True, exist_ok=True)
        for s in speakers:
            number = self.numbers.setdefault(s["sink"], max(self.numbers.values(), default=0) + 1)
            eq = plan.get("correct", True) and not self.flat
            tone = (0, 0, 0) if self.testing or self.flat else self.tone          # test sounds are played as they are
            settings, knobs = carrier_parts(number, s, channels, mode, eq=eq, tone=tone)
            text = with_knobs(settings, knobs)
            running = self.loops.get(s["sink"])
            if running and running[0].returncode is None and running[1] == settings and running[2] != knobs and s["sink"] in here and self.live:
                # Only knobs differ: turn them while the speaker goes on playing. No gap in the sound, and its timing stays.
                if await self.turn(dump, number, {k: v for k, v in knobs.items() if running[2].get(k) != v}):
                    (self.folder / f"speaker-{number}.conf").write_text(text)
                    running = self.loops[s["sink"]] = (running[0], settings, knobs)
            if running and (running[0].returncode is not None or running[1] != settings or running[2] != knobs or s["sink"] not in here):
                await self.stop_loop(s["sink"])
                running = None
            if not running and s["sink"] in here:
                path = self.folder / f"speaker-{number}.conf"
                path.write_text(text)
                proc = await asyncio.create_subprocess_exec("pipewire", "-c", str(path), stdout=asyncio.subprocess.DEVNULL,
                                                            stderr=asyncio.subprocess.DEVNULL)
                self.loops[s["sink"]] = (proc, settings, knobs)
                self.restarts += 1
            volume = round(float(s.get("volume", 1.0)), 2)
            if s["sink"] in here and self.volumes.get(s["sink"]) != (ids[s["sink"]], volume):     # a speaker that came back is set again
                await self.run("wpctl", "set-volume", str(ids[s["sink"]]), f"{volume:.2f}", timeout=6)
                self.volumes[s["sink"]] = (ids[s["sink"]], volume)
        for sink in [k for k in self.loops if k not in {s["sink"] for s in speakers}]:
            await self.stop_loop(sink)

    async def turn(self, dump: str, number: int, knobs: dict[str, float]) -> bool:
        """Turns knobs of a running carrier, and reads them back. False when that can't be done or didn't take,
        so it is started again instead."""
        node = own(dump, f"soiree_take_{number}")
        if not node:
            return False
        items = list(knobs.items())
        for i in range(0, len(items), KNOBS_AT_ONCE):
            values = " ".join('"%s" %s' % (name, value) for name, value in items[i:i + KNOBS_AT_ONCE])
            code, said = await self.run("pw-cli", "set-param", str(node["id"]), "Props", "{ params = [ %s ] }" % values, timeout=6)
            if code != 0 or "Error" in said or "size 8," in said:       # refused, or the command took none of it in
                log.warning("Speaker %d: its settings could not be changed while playing (%s). Starting it again.", number, said.strip()[:80])
                return False
        _, after = await self.run("pw-dump", timeout=6)
        now = knob_values(after, f"soiree_take_{number}")
        wrong = [name for name, value in items if name in now and abs(now[name] - value) > 0.002 + abs(value) * 1e-4]
        if wrong:
            log.warning("Speaker %d: %d of %d settings did not take while playing (%s). Starting it again.", number, len(wrong), len(items), ", ".join(wrong[:3]))
        return not wrong

    async def demo(self) -> None:
        """Plays a short piece of music the ordinary way, fill and sound character included, for hearing a character."""
        await self.stop_sound()
        async with self.lock:
            await self._keep(self.plan)
        path = named(await asyncio.to_thread(music, self.folder / "music.wav"), ["FL", "FR"])     # made once, a few seconds of work: not in everyone's way
        self.player = asyncio.ensure_future(self._play(path, ["FL", "FR"], SINK, remix=True))
        self.sampling = True

    async def set_volume(self, sink: str, volume: float) -> None:
        """One speaker's own loudness, at once, whether surround is on or not."""
        await self.look()
        found = next((s for s in self.present if s["sink"] == sink), None)
        if found:
            await self.run("wpctl", "set-volume", str(found["id"]), f"{volume:.2f}", timeout=6)
            self.volumes[sink] = (found["id"], round(volume, 2))

    async def stand_down(self, dump: str = "") -> None:
        """Sound goes back to the ordinary output."""
        await self.stop_sound()
        await self.stop_loops()
        inner = own(dump, INNER) if dump else None
        if self.active or self.output or inner:
            await self.run("wpctl", "clear-default", timeout=6)
            await self.run("pw-metadata", "-n", "settings", "0", "clock.force-quantum", "0", timeout=6)
            await self.stop_output()
            if inner:
                await self.run("pw-cli", "destroy", str(inner["id"]), timeout=6)
        self.active, self.volumes, self.late_set = False, {}, None

    async def stop_output(self) -> None:
        if self.output:
            proc, self.output = self.output, None
            await _end(proc)

    async def stop_loop(self, sink: str) -> None:
        proc = self.loops.pop(sink)[0]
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
        path = named(SOUNDS[kind](self.folder / f"{kind}-{'-'.join(channels)}-{'-'.join(sounding)}.wav", len(channels), index), channels)
        self.player = asyncio.ensure_future(self._play(path, channels, target))

    async def plain(self) -> None:
        """The carriers start again without the fill, so a test sound stays on the speaker it is sent to."""
        if self.testing:
            return
        async with self.lock:
            self.testing = True
            before, started = {k: v[2] for k, v in self.loops.items()}, self.restarts
            await self._keep(self.plan)
            if self.restarts != started:
                await asyncio.sleep(1.0)
            elif before != {k: v[2] for k, v in self.loops.items()}:
                await asyncio.sleep(0.4)

    async def mic_port(self, source: str) -> str | None:
        """Where a microphone's sound comes out."""
        _, out = await self.run("pw-link", "-o", timeout=6)
        return next((line.strip() for line in out.splitlines() if line.strip().startswith(source + ":capture_")), None)

    async def ear_ports(self, count: int) -> list[str]:
        """The recorder's inputs, in the order of its channels, once it is there. The recorder names them itself:
        asking for names of our own is refused by some versions."""
        for _ in range(16):                     # it takes a moment to show up, longer on a busy box
            await asyncio.sleep(0.25)
            _, there = await self.run("pw-link", "-i", timeout=6)
            ports = [line.strip() for line in there.splitlines() if line.strip().startswith("soiree_ear:")]
            if len(ports) >= count:
                return ports[:count]
        return []

    async def play_and_record(self, port: str, channels: list[str], sounding: list[str], path: Path, what: str, also: tuple = ()) -> tuple | None:
        """Plays a test sound on some channels and records, side by side, what was sent and what the microphone
        at `port` heard. Gives the two as lists of numbers up to 2**31, or None. The recording is not kept.
        `also` names more channels whose sent sound is wanted: they come between the two."""
        sent, count = [sounding[0], *also], 2 + len(also)
        self.folder.mkdir(parents=True, exist_ok=True)
        out = self.folder / "heard.wav"
        out.unlink(missing_ok=True)
        quiet = {"stdout": asyncio.subprocess.DEVNULL, "stderr": asyncio.subprocess.DEVNULL}
        ear = await asyncio.create_subprocess_exec(
            "pw-record", "--target", "0", "-P", "{ node.name=soiree_ear }", "--channels", str(count),
            "--rate", str(RATE), "--format", "s32", str(out), **quiet)
        try:
            ears = await self.ear_ports(count)
            if not ears:
                log.warning("%s on %s: the recorder did not start.", what, "+".join(sounding))
                return None
            for a, b in zip([f"{INNER}:monitor_{c}" for c in sent] + [port], ears):
                code, said = await self.run("pw-link", a, b, timeout=6)
                if code != 0:
                    log.warning("%s on %s: could not connect %s to the recorder: %s", what, "+".join(sounding), a, said.strip()[:120])
                    return None
            await asyncio.sleep(0.5)
            play = await asyncio.create_subprocess_exec("pw-cat", "-p", "--target", SINK, "-P", "{ stream.dont-remix=true }", str(path), **quiet)
            if await asyncio.wait_for(play.wait(), 20) != 0:
                log.warning("%s on %s: the test sound could not be played.", what, "+".join(sounding))
                return None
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
                if w.getnchannels() != count or w.getsampwidth() != 4 or array.array("i").itemsize != 4:
                    return None
                both = array.array("i", w.readframes(w.getnframes()))
        except (OSError, EOFError, wave.Error):
            return None
        finally:
            out.unlink(missing_ok=True)         # what the microphone heard is not kept
        if sys.byteorder == "big":
            both.byteswap()
        return tuple(both[n::count] for n in range(count))

    async def time_against(self, port: str, speakers: list[dict], sink: str, stayed: str) -> tuple[int, int] | None:
        """Plays the chime on the speaker `sink` and on `stayed` at once, and gives how late the microphone heard
        each, in ms. None when either was not clear. The fill is off for those seconds, so each note stays on its
        own speaker; room correction and everything else stay as they are."""
        channels = layout(speakers)
        role = {s["sink"]: ROLES[s["role"]]["take"] for s in speakers}
        if not self.active or sink not in role or stayed not in role:
            return None
        await self.stop_sound(keep_testing=True)
        await self.plain()
        try:
            index = lambda take: [channels.index(c) for c in take]
            path = named(chime_pair(self.folder / f"chime-{'-'.join(channels)}-{'-'.join(role[sink])}-{'-'.join(role[stayed])}.wav", len(channels),
                                    index(role[sink]), index(role[stayed])), channels)
            got = await self.play_and_record(port, channels, role[sink], path, "Chime", also=(role[stayed][0],))
            if not got:
                return None
            own, ref = arrival(got[0], got[2], full=2 ** 31), arrival(got[1], got[2], full=2 ** 31)
            log.info("Chime: the speaker that came back %s, the one that stayed %s", own, ref)
            if not own or not ref or own[1] < SURE or ref[1] < SURE:
                return None
            return own[0], ref[0]
        finally:
            await self.stop_sound()                 # the next keep() brings the fill back
            async with self.lock:
                await self._keep(self.plan)

    async def hear(self, port: str, channels: list[str], sounding: list[str]) -> tuple[int, float] | None:
        """Plays the timing notes on some channels and returns how late the microphone at `port` heard them."""
        index = [channels.index(c) for c in sounding]
        path = named(pulses(self.folder / f"pulses-{'-'.join(channels)}-{'-'.join(sounding)}.wav", len(channels), index), channels)
        both = await self.play_and_record(port, channels, sounding, path, "Timing notes")
        if not both:
            return None
        sent, heard = both
        got = arrival(sent, heard, full=2 ** 31)
        self.heard_level = math.sqrt(sum(v * v for v in heard[::8]) / max(1, len(heard[::8]))) / 2 ** 31        # how loud the room was meanwhile
        if not got or got[1] < SURE:      # for the log: was nothing sent, nothing heard, or was it too unclear
            log.warning("Timing notes on %s: sent peak %d, microphone peak %d (of 32768), found %s", "+".join(sounding),
                        max(map(abs, sent), default=0) >> 16, max(map(abs, heard), default=0) >> 16, got)
        return got

    async def quiet_of(self, port: str, seconds: float = 2.0) -> dict | None:
        """Listens to the room with nothing playing, for its own steady noise: see tone.quiet_room."""
        try:
            import numpy as np
            from . import tone
        except ImportError:
            return None
        self.folder.mkdir(parents=True, exist_ok=True)
        out = self.folder / "quiet.wav"
        out.unlink(missing_ok=True)
        ear = await asyncio.create_subprocess_exec(
            "pw-record", "--target", "0", "-P", "{ node.name=soiree_ear }", "--channels", "1", "--rate", str(RATE), "--format", "s32", str(out),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            ears = await self.ear_ports(1)
            if not ears or (await self.run("pw-link", port, ears[0], timeout=6))[0] != 0:
                return None
            await asyncio.sleep(seconds + 0.3)
        finally:
            if ear.returncode is None:
                ear.send_signal(signal.SIGINT)
                try:
                    await asyncio.wait_for(ear.wait(), 4)
                except asyncio.TimeoutError:
                    ear.kill()
        try:
            with wave.open(str(out)) as w:
                heard = np.frombuffer(w.readframes(w.getnframes()), dtype="<i4").astype(np.float64) / 2 ** 31
        except (OSError, EOFError, wave.Error):
            return None
        finally:
            out.unlink(missing_ok=True)
        return tone.quiet_room(heard[int(0.2 * RATE):])            # the first moment holds the click of switching on

    async def sound_of(self, port: str, channels: list[str], sounding: list[str], quiet: dict | None = None) -> dict | None:
        """Plays the sweep on some channels and returns how that speaker sounds in the room: see tone.response."""
        try:
            import numpy as np
            from . import tone
        except ImportError:
            return None
        index = [channels.index(c) for c in sounding]
        path = named(sweep(self.folder / f"sweep-{'-'.join(channels)}-{'-'.join(sounding)}.wav", len(channels), index), channels)
        both = await self.play_and_record(port, channels, sounding, path, "Sweep")
        if not both:
            return None
        return tone.response(np.array(both[0], dtype=np.float64) / 2 ** 31, np.array(both[1], dtype=np.float64) / 2 ** 31, quiet=quiet)

    async def listen(self, port: str, seconds: float = 12) -> tuple | None:
        """Records what is playing, as it is sent to the speakers (left, right) and as the microphone hears it.
        Gives three lists of numbers, or None. Nothing is played for this, and the recording is not kept."""
        try:
            import numpy as np
        except ImportError:
            return None
        self.folder.mkdir(parents=True, exist_ok=True)
        out = self.folder / "room.wav"
        out.unlink(missing_ok=True)
        quiet = {"stdout": asyncio.subprocess.DEVNULL, "stderr": asyncio.subprocess.DEVNULL}
        mic = next((m for m in self.mics if port.startswith(m["source"] + ":")), None)
        before = None
        ear = await asyncio.create_subprocess_exec(
            "pw-record", "--target", "0", "-P", "{ node.name=soiree_ear }", "--channels", "3",
            "--rate", str(RATE), "--format", "s32", str(out), **quiet)
        try:
            if mic:
                _, said = await self.run("wpctl", "get-volume", str(mic["id"]), timeout=6)
                found = re.search(r"Volume:\s*([0-9.]+)", said)
                before = (found.group(1) if found else "1.0", "MUTED" in said)
                await self.run("wpctl", "set-mute", str(mic["id"]), "0", timeout=6)
                await self.run("wpctl", "set-volume", str(mic["id"]), "1.0", timeout=6)
            ears = await self.ear_ports(3)
            if not ears:
                log.warning("Listening to the room: the recorder did not start.")
                return None
            for a, b in zip((f"{INNER}:monitor_FL", f"{INNER}:monitor_FR", port), ears):
                code, said = await self.run("pw-link", a, b, timeout=6)
                if code != 0:
                    log.warning("Listening to the room: could not connect %s to the recorder: %s", a, said.strip()[:120])
                    return None
            await asyncio.sleep(seconds + 0.5)
        finally:
            if ear.returncode is None:
                ear.send_signal(signal.SIGINT)
                try:
                    await asyncio.wait_for(ear.wait(), 4)
                except asyncio.TimeoutError:
                    ear.kill()
            if mic and before:
                await self.run("wpctl", "set-volume", str(mic["id"]), before[0], timeout=6)
                if before[1]:
                    await self.run("wpctl", "set-mute", str(mic["id"]), "1", timeout=6)
        try:
            with wave.open(str(out)) as w:
                if w.getnchannels() != 3 or w.getsampwidth() != 4:
                    return None
                all3 = np.frombuffer(w.readframes(w.getnframes()), dtype="<i4").astype(np.float64) / 2 ** 31
        except (OSError, EOFError, wave.Error):
            return None
        finally:
            out.unlink(missing_ok=True)         # what the microphone heard is not kept
        return all3[0::3], all3[1::3], all3[2::3]

    async def calibrate(self, plan: dict, port: str, tell=None, timing_only: bool = False) -> dict:
        """Listens to each speaker in turn through a microphone: first the timing notes, then a sweep. With
        `timing_only` the sweep is left out where the notes were clear: that is the quick pass for checking. Changes nothing
        itself: it returns {"speakers": the plan's speakers with new delays, "late_ms": or None, "heard": {speaker: ms
        late before}, "missed": [speakers that weren't heard], "curves": {speaker: how it sounds, see tone.py},
        "levels": {speaker: how loud it is at full volume, in dB}}."""
        if not self.active:
            raise Problem("Switch surround sound on first.")
        await self.stop_sound(keep_testing=True)
        async with self.lock:                   # the speakers play alone and as they are: no fill, no room correction
            self.testing = self.flat = True
            await self._keep(self.plan)
            await asyncio.sleep(1.0)
        mic = next((m for m in self.mics if port.startswith(m["source"] + ":")), None)
        before = None
        if mic:                             # the microphone listens at its highest setting, and gets its own back afterwards
            _, said = await self.run("wpctl", "get-volume", str(mic["id"]), timeout=6)
            found = re.search(r"Volume:\s*([0-9.]+)", said)
            before = (found.group(1) if found else "1.0", "MUTED" in said)
            await self.run("wpctl", "set-mute", str(mic["id"]), "0", timeout=6)
            await self.run("wpctl", "set-volume", str(mic["id"]), "1.0", timeout=6)
        speakers = plan.get("speakers") or []
        channels, here = layout(speakers), {s["sink"] for s in self.present}
        heard, missed = {}, []
        curves: dict[str, list[float]] = {}
        levels: dict[str, float] = {}
        unsure: dict[str, list[int]] = {}
        noisy: list[str] = []
        swept: dict[str, float] = {}
        by_tone: list[str] = []             # timed from the gliding tone, because the notes were not clear
        unclear: list[str] = []             # the microphone heard it, but neither sound was clear enough to time it
        try:
            quiet = await self.quiet_of(port)                   # first the room by itself: its own steady noise
            for _ in range(2):                                  # someone was talking just then: wait for a calmer moment
                if not quiet or quiet.get("steady", True):
                    break
                if tell:
                    await tell({"label": "", "n": 0, "of": 0, "wait": True})
                await asyncio.sleep(1.0)
                more = await self.quiet_of(port)
                if more and more["rms"] < quiet["rms"]:
                    quiet = more
            if quiet:
                log.info("The room by itself: %.1f dB below full, %s", -20 * math.log10(max(quiet["rms"], 1e-9)), "steady" if quiet.get("steady", True) else "not steady")
            todo = [s for s in speakers if s["sink"] in here]
            for n, s in enumerate(todo):
                if tell:
                    await tell({"label": s.get("label") or s["sink"], "n": n + 1, "of": len(todo)})
                got = None
                for _ in range(2):                              # a second try, in case someone spoke over the first
                    got = await self.hear(port, channels, ROLES[s["role"]]["take"])
                    if got and got[1] >= SURE:
                        break
                timed = bool(got and got[1] >= SURE)
                audible = bool(quiet and self.heard_level > 2 * quiet["rms"])
                if timed:
                    heard[s["sink"]] = got[0]
                if not (timing_only and timed):                 # the gliding tone, also when the notes were not clear: it can time a speaker too
                    sound = None
                    for again in range(1 if timing_only else 3):                      # someone talking, a door: that sweep is thrown away and played again
                        if again and tell:
                            await tell({"label": s.get("label") or s["sink"], "n": n + 1, "of": len(todo), "again": True})
                        new = await self.sound_of(port, channels, ROLES[s["role"]]["take"], quiet)
                        if new:
                            log.info("Sweep on %s, try %d: level %.1f dB, other noise over %d%% of it, %d of %d pitches under the room's noise",
                                     s.get("label") or s["sink"], again + 1, new["level"], round(100 * new.get("other", 0)), len(new.get("unsure", [])), len(new["bands"]))
                        if new and (sound is None or new.get("other", 0) < sound.get("other", 0)):
                            sound = new
                        if not new or new.get("other", 0) <= TOO_MUCH_NOISE:
                            break
                        await asyncio.sleep(1.5)
                    if sound and not timed and not sound.get("clear"):
                        sound = None        # without the notes, only a tone that is beyond doubt counts as this speaker
                    if sound:
                        swept[s["sink"]] = sound["late_ms"]
                        if not timed:       # one long tone gets through where short notes are swallowed or reshaped by the speaker
                            heard[s["sink"]] = int(round(sound["late_ms"]))
                            by_tone.append(s["sink"])
                            log.info("%s: the notes were not clear (%s), timed from the gliding tone: %d ms", s.get("label") or s["sink"], got, heard[s["sink"]])
                    if sound and not timing_only:               # at the volume it has now; worked back to full volume
                        curves[s["sink"]] = sound["bands"]
                        levels[s["sink"]] = sound["level"] - 60 * math.log10(max(0.1, min(1.0, float(s.get("volume", 1.0)))))
                        unsure[s["sink"]] = sound.get("unsure", [])
                        if sound.get("other", 0) > TOO_MUCH_NOISE:
                            noisy.append(s["sink"])             # even the best of three had other noise over it
                if s["sink"] not in heard:
                    missed.append(s["sink"])
                    if audible:
                        unclear.append(s["sink"])
                    log.info("%s was not heard: notes %s, the room %s while it played", s.get("label") or s["sink"], got,
                             "was louder than by itself" if audible else "was no louder than by itself")
        finally:
            self.testing = self.flat = False
            if mic and before:
                await self.run("wpctl", "set-volume", str(mic["id"]), before[0], timeout=6)
                if before[1]:
                    await self.run("wpctl", "set-mute", str(mic["id"]), "1", timeout=6)
        if not heard:
            raise Problem("The microphone didn't hear the speakers. Turn the volume up, put the microphone where you sit, and try again.")
        new, late = settle(speakers, at_seat(heard, speakers, plan.get("mic")))
        return {"speakers": new, "late_ms": late, "heard": heard, "missed": missed, "curves": curves, "levels": levels,
                "unsure": unsure, "noisy": noisy, "room": quiet, "swept": swept, "by_tone": by_tone, "unclear": unclear}

    async def _play(self, path: Path, channels: list[str], target: str, remix: bool = False) -> None:
        proc = None
        try:
            for _ in range(8):          # a few minutes at most, in case nobody stops it
                proc = await asyncio.create_subprocess_exec(
                    "pw-cat", "-p", "--target", target, "-P", "{ stream.dont-remix=true }" if target == SINK and not remix else "{ }", str(path),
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
        self.sampling = False
        if not keep_testing:
            self.testing = False        # the next keep() brings the fill back
