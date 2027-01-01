#!/usr/bin/env python3
"""The checks behind ci/sound-check.sh. Prints one line per check."""
import asyncio
import json
import struct
import sys
import wave
from pathlib import Path

from nokaze_tv import surround, system

WORK = Path(sys.argv[1])
STEP_MS = 1.5         # how exact the timing of two speakers of the same kind has to be, in ms
STEP = 2 * surround.STEP_FRAMES / surround.RATE * 1000 + 1      # and of two different kinds: carriers may start two steps apart
failed = []


def say(name, good, detail=""):
    print(f"SOUND {name}: {'ok' if good else 'FAILED'}{' - ' + detail if detail else ''}", flush=True)
    if not good:
        failed.append(name)


async def sh(*cmd, timeout=10):
    return await system.run(*cmd, timeout=timeout)


async def dumped():
    """Everything the sound system has, read again if it changed halfway through."""
    for _ in range(5):
        _, dump = await sh("pw-dump")
        try:
            return json.loads(dump)
        except ValueError:
            await asyncio.sleep(0.3)
    return []


async def stand_in(name):
    """A speaker that goes nowhere."""
    await sh("pw-cli", "create-node", "adapter", '{ factory.name=support.null-audio-sink node.name="%s" node.description="%s" '
             "media.class=Audio/Sink audio.position=[ FL FR ] monitor.channel-volumes=true object.linger=true }" % (name, name))


async def listen(names, seconds, play):
    """Records what the stand-in speakers were sent, on one clock, while `play` runs."""
    out = WORK / "heard.wav"
    out.unlink(missing_ok=True)
    channels = len(names) * 2
    rec = await asyncio.create_subprocess_exec(
        "pw-record", "--target", "0", "-P", "{ node.name=rig }", "--channels", str(channels),
        "--channel-map", ",".join(f"AUX{n}" for n in range(channels)), "--rate", "48000", str(out),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    await asyncio.sleep(1)
    for n, name in enumerate(names):
        for side, port in enumerate(("FL", "FR")):
            await sh("pw-link", f"{name}:monitor_{port}", f"rig:input_AUX{n * 2 + side}")
    await asyncio.sleep(0.5)
    await play()
    await asyncio.sleep(seconds)
    rec.send_signal(2)
    await rec.wait()
    with wave.open(str(out)) as w:
        ch, n = w.getnchannels(), w.getnframes()
        raw = struct.unpack(f"<{n * ch}h", w.readframes(n))
    heard = {}
    for k, name in enumerate(names):
        for side in (0, 1):
            c, hits, i = k * 2 + side, [], 0
            peak = max((abs(raw[j * ch + c]) for j in range(n)), default=0)
            while i < n:
                if abs(raw[i * ch + c]) > max(800, peak * 0.3):
                    hits.append(i / 48000 * 1000)
                    i += int(48000 * 0.3)
                else:
                    i += 1
            heard[(name, side)] = {"peak": peak, "hits": hits}
    return heard


def gap(heard, a, b):
    """How much later b sounds than a, in ms, going by the clicks both got."""
    x, y = heard[(a, 0)]["hits"], heard[(b, 0)]["hits"]
    pairs = [(p, min(y, key=lambda q: abs(q - p))) for p in x] if y else []
    diffs = sorted(q - p for p, q in pairs if abs(q - p) < 280)
    return diffs[len(diffs) // 2] if diffs else None


async def main():
    box = surround.Surround(system.run, WORK / "sounds")
    names = ["tv", "rear_l", "rear_r"]
    for name in names:
        await stand_in(name)
    await asyncio.sleep(1)
    await box.look()
    say("finds the speakers", [s["sink"] for s in box.present] == sorted(names), str([s["sink"] for s in box.present]))

    plan = {"on": True, "late_ms": 0, "speakers": [
        {"sink": "tv", "role": "front", "delay_ms": 0}, {"sink": "rear_l", "role": "rear_left", "delay_ms": 80},
        {"sink": "rear_r", "role": "rear_right", "delay_ms": 130}]}
    channels = surround.layout(plan["speakers"])
    await box.keep(plan)
    await asyncio.sleep(2.5)
    _, default = await sh("wpctl", "inspect", "@DEFAULT_AUDIO_SINK@")
    say("apps play to the surround output", surround.SINK in default and box.active)

    # Everything at once: each speaker gets the click, single speakers on both of their sides, each at its own time.
    heard = await listen(names, 5, lambda: box.sound("click", channels, channels))
    await box.stop_sound()
    both = all(heard[(n, s)]["peak"] > 3000 for n in names for s in (0, 1))
    say("every speaker plays, on both of its sides", both, str({f"{n}{'LR'[s]}": heard[(n, s)]["peak"] for n in names for s in (0, 1)}))
    base = {n: gap(heard, "tv", n) for n in ("rear_l", "rear_r")}
    want = {"rear_l": 80, "rear_r": 130}
    spread = base["rear_r"] - base["rear_l"] if None not in base.values() else None
    say("the delays hold each speaker back", None not in base.values() and all(abs(base[n] - want[n]) <= STEP for n in want),
        f"after the TV: {base}, asked for {want}")
    say("two speakers of the same kind differ by what was asked", spread is not None and abs(spread - 50) <= STEP_MS,
        f"{spread} ms between the rears, asked for 50")

    # One channel only goes to its own speaker.
    heard = await listen(names, 3, lambda: box.sound("click", channels, ["RL"]))
    await box.stop_sound()
    say("a channel reaches only its own speaker", heard[("rear_l", 0)]["peak"] > 3000 and max(heard[(n, s)]["peak"] for n in ("tv", "rear_r") for s in (0, 1)) < 300,
        str({n: heard[(n, 0)]["peak"] for n in names}))

    # A stereo pair plays left on its left speaker, or on its right one when the two stand the other way round.
    heard = await listen(names, 3, lambda: box.sound("click", channels, ["FL"]))
    await box.stop_sound()
    straight = (heard[("tv", 0)]["peak"], heard[("tv", 1)]["peak"])
    plan["speakers"] = [dict(s, swap=True) if s["sink"] == "tv" else s for s in plan["speakers"]]
    await box.keep(plan)
    await asyncio.sleep(4)
    heard = await listen(names, 3, lambda: box.sound("click", channels, ["FL"]))
    await box.stop_sound()
    swapped = (heard[("tv", 0)]["peak"], heard[("tv", 1)]["peak"])
    say("a stereo pair keeps left and right apart, and can be swapped", straight[0] > 3000 and straight[1] < 300 and swapped[1] > 3000 and swapped[0] < 300,
        f"left sound on its (left, right) speaker: {straight}, swapped: {swapped}")
    plan["speakers"] = [{k: v for k, v in s.items() if k != "swap"} for s in plan["speakers"]]
    await box.keep(plan)
    await asyncio.sleep(4)

    # A subwoofer plugged into the front speaker: the subwoofer's channel comes out of that speaker, and nowhere else.
    plan["speakers"] = [dict(s, sub=True) if s["sink"] == "tv" else s for s in plan["speakers"]]
    with_sub = surround.layout(plan["speakers"])
    await box.keep(plan)
    for _ in range(20):                     # the output is made anew with one more channel: wait until it is there
        await asyncio.sleep(0.5)
        mine = surround.own_sink(await box.look())
        if mine and mine["channels"] == with_sub:
            break
    await asyncio.sleep(3)
    heard = await listen(names, 3, lambda: box.sound("click", with_sub, ["LFE"]))
    await box.stop_sound()
    got = {f"{n}{'LR'[s]}": heard[(n, s)]["peak"] for n in names for s in (0, 1)}
    say("a subwoofer wired to a speaker gets its channel through that speaker", with_sub == ["FL", "FR", "LFE", "RL", "RR"]
        and min(got["tvL"], got["tvR"]) > 3000 and max(v for k, v in got.items() if not k.startswith("tv")) < 300, str(got))
    plan["speakers"] = [{k: v for k, v in s.items() if k != "sub"} for s in plan["speakers"]]
    await box.keep(plan)
    await asyncio.sleep(3)

    # Ordinary stereo sound, here on the left only: the fill carries it to the rear speakers.
    stereo = surround.click_track(WORK / "stereo.wav", 2, [0], seconds=4)

    async def play_stereo():
        await asyncio.create_subprocess_exec("pw-cat", "-p", "--target", surround.SINK, str(stereo),
                                             stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)

    got = {}
    for mode in ("effect", "same", "off"):
        plan["fill"] = mode
        await box.keep(plan)
        await asyncio.sleep(2)
        heard = await listen(names, 4.5, play_stereo)
        got[mode] = {n: heard[(n, 0)]["peak"] for n in names}
    front = got["effect"]["tv"]
    say("stereo sound also plays on the rear speakers", front > 3000 and got["effect"]["rear_l"] > front * 0.4 and got["effect"]["rear_r"] > front * 0.2, str(got["effect"]))
    say("'same on every speaker' copies each side", got["same"]["rear_l"] > front * 0.8 and got["same"]["rear_r"] < 300, str(got["same"]))
    say("'front only' leaves the rear speakers silent", got["off"]["tv"] > 3000 and max(got["off"]["rear_l"], got["off"]["rear_r"]) < 300, str(got["off"]))
    plan["fill"] = "effect"
    await box.keep(plan)

    # Moving one speaker later by 40 ms shows up as 40 ms.
    plan["speakers"] = surround.shift(plan["speakers"], "rear_r", 40)
    await box.keep(plan)
    await asyncio.sleep(2.5)
    heard = await listen(names, 5, lambda: box.sound("click", channels, channels))
    await box.stop_sound()
    after = gap(heard, "tv", "rear_r")
    say("moving a speaker 40 ms later moves it 40 ms", after is not None and abs((after - base["rear_r"]) - 40) <= STEP_MS, f"{base['rear_r']} -> {after}")

    # The volume keys turn every speaker down together.
    loud = heard[("rear_l", 0)]["peak"]
    await sh("wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "0.5")
    heard = await listen(names, 3, lambda: box.sound("click", channels, channels))
    await box.stop_sound()
    quiet = heard[("rear_l", 0)]["peak"]
    say("the volume keys reach every speaker", 0 < quiet < loud * 0.6, f"{loud} -> {quiet}")
    await sh("wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "1.0")

    # A microphone sets the timing. The stand-in room: every speaker is slow by its own amount
    # before its sound reaches the "microphone", as Bluetooth speakers are.
    await stand_in("room")
    # They also differ in sound: the rear left one is honky (8 dB too much around 1 kHz), the rear right one only half as loud.
    slow = {"tv": 0.02, "rear_l": 0.18, "rear_r": 0.24}
    colour = {"rear_l": '{ type = builtin name = tone%s label = bq_peaking control = { "Freq" = 1000.0 "Q" = 1.4 "Gain" = 8.0 } }'}
    loud = {"rear_r": 0.5}
    for name, seconds in slow.items():
        nodes, links, outs = [], [], []
        for side in "LR":
            nodes.append('{ type = builtin name = way%s label = delay config = { "max-delay" = 2 } control = { "Delay (s)" = %.3f } }' % (side, seconds))
            nodes.append((colour.get(name) or '{ type = builtin name = tone%s label = copy }') % side)
            nodes.append('{ type = builtin name = far%s label = mixer control = { "Gain 1" = %.2f } }' % (side, loud.get(name, 1.0)))
            links.append('{ output = "way%s:Out" input = "tone%s:In" } { output = "tone%s:Out" input = "far%s:In 1" }' % (side, side, side, side))
            outs.append(f'"far{side}:Out"')
        air = WORK / f"air-{name}.conf"
        air.write_text(surround.HEAD + """    { name = libpipewire-module-filter-chain
      args = {
        filter.graph = { nodes = [ %s ] links = [ %s ] inputs = [ "wayL:In" "wayR:In" ] outputs = [ %s ] }
        capture.props = { node.name = "air_take_%s" target.object = "%s" stream.capture.sink = true audio.position = [ FL FR ] }
        playback.props = { node.name = "air_give_%s" target.object = "room" audio.position = [ FL FR ] }
      }
    }
]
""" % (" ".join(nodes), " ".join(links), " ".join(outs), name, name, name))
        await asyncio.create_subprocess_exec("pipewire", "-c", str(air), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    await asyncio.sleep(2)
    plan["speakers"] = [dict(s, delay_ms=0) for s in plan["speakers"]]
    await box.keep(plan)
    await asyncio.sleep(2)
    started = box.restarts
    first = await box.calibrate(plan, "room:monitor_FL")
    raw = first["heard"]
    say("the microphone hears how slow each speaker is", not first["missed"] and len(raw) == 3
        and abs((raw["rear_l"] - raw["tv"]) - 160) <= STEP and abs((raw["rear_r"] - raw["tv"]) - 220) <= STEP,
        f"heard {raw} ms, the room makes them {dict((k, int(v * 1000)) for k, v in slow.items())} ms slow")
    plan["speakers"], plan["late_ms"] = first["speakers"], first["late_ms"] or 0
    await box.keep(plan)
    await asyncio.sleep(2.5)
    again = await box.calibrate(plan, "room:monitor_FL")
    spread = max(again["heard"].values()) - min(again["heard"].values()) if again["heard"] else None
    say("measuring, setting the delays and measuring again never starts a speaker's program again", box.restarts == started, f"started {box.restarts - started} times meanwhile")
    say("after that every speaker arrives together", spread is not None and not again["missed"] and spread <= 2,
        f"now {again['heard']} ms, delays {dict((s['sink'], s['delay_ms']) for s in plan['speakers'])}")
    total = surround.lateness(plan)
    say("and it knows how late the sound is against the picture", abs(total - max(again["heard"].values())) <= 2,
        f"noted {total} ms, measured {max(again['heard'].values())} ms")

    # The long gliding tone can time a speaker too, for one whose short notes come out unclear. Both ways must agree.
    both_ways = {n: (first["heard"].get(n), first.get("swept", {}).get(n)) for n in names}
    say("the long tone alone gives the same timing as the notes", all(a is not None and b is not None and abs(a - b) <= 2 for a, b in both_ways.values()) and not first.get("by_tone"),
        f"notes and tone, in ms: {both_ways}")
    # The same run hears how loud each speaker is and how it sounds, and sets loudness and room correction from that.
    from nokaze_tv import tone
    levels, curves = first["levels"], first["curves"]
    say("it hears that one speaker is half as loud", len(levels) == 3 and abs((levels["tv"] - levels["rear_r"]) - 6.0) <= 1.5,
        f"loudness at full volume, in dB: { {k: round(v, 1) for k, v in levels.items()} }")
    tuned, quiet = tone.tune(plan["speakers"], curves, levels)
    by = {s["sink"]: s for s in tuned}
    honk = [f for f in by["rear_l"].get("eq") or [] if 790 <= f[0] <= 1270 and f[2] <= -3]
    say("it hears that one speaker is honky, and turns that down", bool(honk) and not by["tv"].get("eq"), f"rear left: {by['rear_l'].get('eq')}, front: {by['tv'].get('eq')}")
    plan["speakers"] = tuned
    await box.keep(plan)
    await asyncio.sleep(3)
    await box.plain()                           # one speaker at a time, but with its volume and its filters in place
    await asyncio.sleep(1)
    now = {n: await box.sound_of("room:monitor_FL", channels, surround.ROLES[by[n]["role"]]["take"]) for n in names}
    all_heard = all(now.values())
    apart = max(v["level"] for v in now.values()) - min(v["level"] for v in now.values()) if all_heard else None
    at_1k = tone.BANDS.index(min(tone.BANDS, key=lambda b: abs(b - 1000)))
    honk_now = (now["rear_l"]["bands"][at_1k] - now["rear_l"]["level"]) - (now["tv"]["bands"][at_1k] - now["tv"]["level"]) if all_heard else None
    say("after that all speakers are equally loud", all_heard and apart <= 1.5, f"{apart and round(apart, 1)} dB between the loudest and the quietest, volumes { {n: by[n]['volume'] for n in names} }")
    say("and the honky one sounds like the front one", all_heard and abs(honk_now) <= 2.5, f"around 1 kHz it is {honk_now and round(honk_now, 1)} dB off the front speaker, was 8")
    await box.stop_sound()

    # A Bluetooth speaker that comes back plays late by a new amount. Here the rear left one is 30 ms later than it
    # was. It and the front speaker play the chime at the same moment, and the microphone tells the two apart.
    plan["speakers"] = [dict(s, delay_ms=s["delay_ms"] + 30) if s["sink"] == "rear_l" else s for s in plan["speakers"]]
    await box.keep(plan)
    await asyncio.sleep(2)
    started = box.restarts
    got = await box.time_against("room:monitor_FL", plan["speakers"], "rear_l", "tv")
    say("the chime hears how far a speaker that came back is off", got is not None and abs((got[0] - got[1]) - 30) <= 2,
        f"heard {got and got[0]} ms and {got and got[1]} ms, so {got and got[0] - got[1]} ms apart; it was set 30 ms late")
    if got:
        plan["speakers"], plan["late_ms"], move = surround.rejoin(plan["speakers"], plan.get("late_ms"), "rear_l", got[0], got[1])
        await box.keep(plan)
        await asyncio.sleep(1.5)
        again = await box.time_against("room:monitor_FL", plan["speakers"], "rear_l", "tv")
        say("and set right by that, it arrives with the others again", again is not None and abs(again[0] - again[1]) <= 2 and box.restarts == started,
            f"moved by {move} ms, now {again and again[0] - again[1]} ms apart, speaker programs started {box.restarts - started} times meanwhile")

    # The sound character: more bass and less treble, set while the speakers go on playing.
    await box.keep(plan)
    await asyncio.sleep(5)                      # the speakers' programs start again here: let them settle before the tone's low start
    front = surround.ROLES[by["tv"]["role"]]["take"]
    as_made = await box.sound_of("room:monitor_FL", channels, front)
    running, started = {k: v[0].pid for k, v in box.loops.items()}, box.restarts
    box.tone = (6, 0, -6)
    await box.keep(plan)
    await asyncio.sleep(1.5)
    still = {k: v[0].pid for k, v in box.loops.items()}
    shaped = await box.sound_of("room:monitor_FL", channels, front)
    around = lambda s, low, high: sum(v for c, v in zip(tone.BANDS, s["bands"]) if low <= c <= high) / sum(1 for c in tone.BANDS if low <= c <= high)
    tilt = lambda s, low, high: around(s, low, high) - around(s, 700, 1400)
    bass = tilt(shaped, 45, 70) - tilt(as_made, 45, 70) if as_made and shaped else None
    treble = tilt(shaped, 7500, 10500) - tilt(as_made, 7500, 10500) if as_made and shaped else None       # just above where the highs begin to turn
    say("a sound character is set while the speakers go on playing", running == still and len(still) == 3 and box.restarts == started, f"speaker programs before {sorted(running.values())}, after {sorted(still.values())}")
    say("and it is heard: more bass, less treble", bass is not None and 4.5 <= bass <= 6.5 and -6.5 <= treble <= -2.5,
        f"asked for +6 dB of bass and -6 dB of treble, heard {bass and round(bass, 1)} and {treble and round(treble, 1)} dB")
    box.live = False                            # the other way, for sound systems that can't: the speakers are started again
    box.tone = (0, 0, 0)
    await box.keep(plan)
    await asyncio.sleep(3)
    back = await box.sound_of("room:monitor_FL", channels, front)
    say("and taken away again it sounds as it was made", bool(back and as_made) and abs(tilt(back, 45, 70) - tilt(as_made, 45, 70)) <= 1 and abs(around(back, 700, 1400) - around(as_made, 700, 1400)) <= 1,
        f"bass {back and as_made and round(tilt(back, 45, 70) - tilt(as_made, 45, 70), 1)} dB off, loudness {back and as_made and round(around(back, 700, 1400) - around(as_made, 700, 1400), 1)} dB off")
    box.live = True
    # Keeping in time while something plays: no test sound, only a "film" from an app. First everything is in time,
    # then the rear left speaker is set 30 ms late, as if it had reconnected with a different lateness.
    import random
    from nokaze_tv import live
    rng = random.Random(6)
    film = WORK / "film.wav"
    with wave.open(str(film), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(48000)
        frames = bytearray()
        for _ in range(48000 * 40):
            voice = rng.uniform(-5000, 5000)        # a voice in the middle, and some sound of its own on each side
            frames += struct.pack("<hh", int(voice + rng.uniform(-2500, 2500)), int(voice + rng.uniform(-2500, 2500)))
        w.writeframes(bytes(frames))
    # (The rear right speaker is set 1 ms late first: in a real room two speakers never arrive at the very same instant.)
    plan["speakers"] = [dict(s, delay_ms=s["delay_ms"] + 1) if s["sink"] == "rear_r" else s for s in plan["speakers"]]
    await box.keep(plan)                        # after the test notes the rear speakers get their share of the sound again
    await asyncio.sleep(3)
    app = await asyncio.create_subprocess_exec("pw-cat", "-p", "--target", surround.SINK, "-P", "{ node.name=some_app }", str(film),
                                               stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    await asyncio.sleep(2)
    busy = surround.playing(json.dumps(await dumped()))
    fill = surround.FILLS["effect"]["delay"] * 1000
    heard = await box.listen("room:monitor_FL")
    first = live.measure(*heard, fill) if heard else {}
    if not first:                               # for reading: why nothing came of it on this version
        try:
            import numpy
            print(f"SOUND (listening) numpy {numpy.__version__}, heard {'nothing' if heard is None else [len(h) for h in heard]}", flush=True)
        except ImportError as e:
            print(f"SOUND (listening) no numpy: {e}", flush=True)
        for extra in (["--channel-map", "AUX0,AUX1,AUX2"], []):
            print("SOUND (recording by hand)", extra, await system.run("timeout", "2", "pw-record", "--target", "0", "--channels", "3", *extra, "--rate", "48000",
                                                                       "--format", "s32", str(WORK / "by-hand.wav"), timeout=10), flush=True)
        if heard:
            import numpy as np
            print("SOUND (levels)", [float(np.max(np.abs(h))) for h in heard], flush=True)
    plan["speakers"] = [dict(s, delay_ms=s["delay_ms"] + 30) if s["sink"] == "rear_l" else s for s in plan["speakers"]]
    await box.keep(plan)
    await asyncio.sleep(3)
    heard = await box.listen("room:monitor_FL")
    second = live.measure(*heard, fill) if heard else {}
    app.kill()
    show = lambda got: {k: (round(v[0], 1) if isinstance(v, tuple) else round(v)) for k, v in got.items()}
    ok = lambda got, name, want: name in got and abs(got[name][0] - want) <= 1.5
    say("from a film's sound alone it hears that the speakers are in time", busy and ok(first, "rear_left", 0) and ok(first, "rear_right", 1), f"{show(first)}")
    say("and that one has drifted, and by how much", ok(second, "rear_left", 30) and ok(second, "rear_right", 1), f"{show(second)}")
    plan["speakers"] = [dict(s, delay_ms=s["delay_ms"] - (30 if s["sink"] == "rear_l" else 1 if s["sink"] == "rear_r" else 0)) for s in plan["speakers"]]
    await box.keep(plan)
    await asyncio.sleep(2)

    silent = await stand_in("nobody") or await box.hear("nobody:monitor_FL", channels, ["FL", "FR"])
    say("a microphone that hears nothing is not trusted", silent is None or silent[1] < surround.SURE, str(silent))
    plan["late_ms"] = 0
    await box.stop_sound()
    await sh("pkill", "-f", "pipewire -c .*air-")
    for name in ("room", "nobody"):
        await sh("pw-cli", "destroy", str(next(o["id"] for o in await dumped() if (o.get("info") or {}).get("props", {}).get("node.name") == name)))
    await box.keep(plan)
    await asyncio.sleep(2)

    # Lip-sync. A player can only hold the picture back if it is told how late the sound is.
    # These lines are for reading, not pass or fail: they show what this version of the sound system passes on.
    async def told():
        """How late the sound is said to be at each stop on the way to the front speaker, in ms: 'in' is how old it
        is when it gets there, 'out' is how long it still has to go. A player reads 'out' at the surround output."""
        objects = await dumped()
        names = {o["id"]: ((o.get("info") or {}).get("props") or {}).get("node.name") for o in objects}
        out = {}
        for o in objects:
            info = o.get("info") or {}
            props = info.get("props") or {}
            node = names.get(props.get("node.id"))
            if not o.get("type", "").endswith("Port") or not str(props.get("port.name", "")).endswith("_FL"):
                continue
            if node not in (surround.SINK, surround.DOOR, surround.INNER, "tv"):
                continue
            for l in (info.get("params") or {}).get("Latency") or []:
                ms = round(l.get("maxNs", 0) / 1e6 + l.get("maxRate", 0) / 48 + l.get("maxQuantum", 0) * 5.3)
                key = f"{node.replace('soiree_', '')}:{props['port.name'].split('_')[0]}"
                out[key] = out.get(key, "") + f" {'in' if l.get('direction') == 'Input' else 'out'}={ms}"
        return "; ".join(f"{k}{v}" for k, v in sorted(out.items()))

    plan["speakers"] = [dict(s, delay_ms=100) if s["sink"] == "tv" else s for s in plan["speakers"]]
    plan["late_ms"] = 40
    await box.keep(plan)
    await box.sound("hiss", channels, channels)
    await asyncio.sleep(2.5)
    print(f"SOUND lip-sync, in detail: {await told()}", flush=True)
    said = surround.said_late(json.dumps(await dumped())).get(surround.SINK, 0)
    print(f"SOUND players are told the sound is late: {'yes' if abs(said - 140) <= 12 else 'NO (this version of the sound system cannot)'} - "
          f"told {said} ms, it is {surround.lateness(plan)} ms", flush=True)
    await box.stop_sound()
    plan["late_ms"] = 0

    # A rear speaker is switched off: the others carry on and nothing loops back.
    rear = next(o["id"] for o in await dumped() if (o.get("info") or {}).get("props", {}).get("node.name") == "rear_l")
    await sh("pw-cli", "destroy", str(rear))
    await asyncio.sleep(1.5)
    _, links = await sh("pw-link", "-l")
    howl, port = [], ""
    for line in links.splitlines():         # nothing of ours may end up playing into our own outputs
        if not line.startswith(" "):
            port = line.strip()
        elif "soiree_give" in line and "soiree_" in port and "soiree_give" not in port and "soiree_take" not in port:
            howl.append(f"{line.strip()} {port}")
    await box.keep(plan)
    await asyncio.sleep(2)
    say("a speaker that goes away leaves no loop", not howl and "rear_l" not in box.loops and box.active, f"carriers left: {sorted(box.loops)}")
    heard = await listen(["tv", "rear_r"], 3, lambda: box.sound("click", channels, channels))
    await box.stop_sound()
    say("the others carry on", heard[("tv", 0)]["peak"] > 3000 and heard[("rear_r", 0)]["peak"] > 3000)

    # The front speaker goes away: surround stands down and sound returns to the ordinary output.
    tv = next(o["id"] for o in await dumped() if (o.get("info") or {}).get("props", {}).get("node.name") == "tv")
    await sh("pw-cli", "destroy", str(tv))
    await asyncio.sleep(1)
    await box.keep(plan)
    await asyncio.sleep(1)
    _, dump = await sh("pw-dump")
    say("without a front speaker it stands down", surround.own_sink(dump) is None and surround.own(dump, surround.INNER) is None
        and not box.loops and not box.output and not box.active)
    return 1 if failed else 0


sys.exit(asyncio.run(main()))
