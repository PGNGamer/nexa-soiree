"""How each speaker sounds in the room, and what to do about it.

Every speaker plays one sweep, a tone that glides from low to high. From what the
microphone hears, this works out how loud the speaker plays each pitch, compared
with what was sent. Two things are done with that:

- Loudness: how loud the speaker is in the range of voices, so all speakers can be
  set equally loud where you sit.
- Room correction: a few gentle filters per speaker. Rooms make some low notes boom;
  those are turned down. A single pitch that rings out over its neighbours, which is
  what makes voices muddy, honky or harsh, is turned down on the front speaker. And
  the other speakers are brought towards the sound of the front speaker, so a voice
  doesn't change colour as it moves around the room.

A room is never silent. Two kinds of noise are told apart:

- The room's own steady noise (a fan, traffic, a fridge) is listened to first, with nothing
  playing. A pitch where a speaker doesn't stand clear of that noise is left alone: what
  can't be heard properly isn't corrected.
- Noise that comes and goes (someone talking, a door, a dog) is found during each sweep:
  what the microphone heard is compared with what the speaker alone would explain, and
  what is left over is checked against the steady noise. If too much is left over, that
  sweep is thrown away and played again.

What it will not do: make up bass a small speaker doesn't have, or push any pitch up
by more than a little. A microphone colours what it hears too, which is why the
speakers are matched to each other and not to an ideal: the microphone's own colour
is the same for all of them and drops out.

The arithmetic needs numpy. `surround.py` plays and records; `core.py` saves the result.
"""
from __future__ import annotations

import math

RATE = 48000
LOW, HIGH, SWEEP_SECONDS = 40.0, 14000.0, 2.8
BANDS = [50 * 2 ** (n / 3) for n in range(24)]         # a third of an octave apart, 50 Hz to 10 kHz
MOST_FILTERS = 6
DEEPEST, HIGHEST = -9.0, 4.0                            # how far a pitch may be turned down and up, in dB
RING, RING_DEEPEST = 3.0, -6.0                          # a single pitch this far over its neighbours rings; it is turned down by at most this
WORTH = 2.0                                             # smaller differences than this are left alone
CLEAR_DB = 6.0                                          # a pitch must stand this far above the room's steady noise to be judged
LOUDER_DB = 8.0                                         # other noise counts when it is this far above the room's steady noise ...
CLEAR_FLOOR, CLEAR_ALONE = 25.0, 3.0    # for timing a speaker by the gliding tone alone: over the room's noise, and over any other spike
STEADY = 2.0                        # a room is steady when its loud moments are at most this many times its quiet ones
BESIDE_DB = -20.0                                       # ... and not this far below the speaker's own sound
TOO_MUCH = 0.12                                         # a sweep is thrown away when other noise covers more of it than this share


def sweep_value(i: int, level: float = 12000.0, rate: int = RATE) -> float:
    """Sample `i` of the sweep: a tone gliding from LOW to HIGH, starting and ending softly."""
    t, whole = i / rate, SWEEP_SECONDS
    if t < 0 or t >= whole:
        return 0.0
    grow = math.log(HIGH / LOW)
    turn = 2 * math.pi * LOW * whole / grow * (math.exp(t / whole * grow) - 1)
    return level * min(1.0, t / 0.03, (whole - t) / 0.03) * math.sin(turn)


def peaking_db(freq: float, q: float, gain_db: float, at: float, rate: int = RATE) -> float:
    """What one filter does at the pitch `at`, in dB. The same filter PipeWire's `bq_peaking` makes."""
    a = 10 ** (gain_db / 40)
    w0 = 2 * math.pi * freq / rate
    alpha = math.sin(w0) / (2 * q)
    b = (1 + alpha * a, -2 * math.cos(w0), 1 - alpha * a)
    c = (1 + alpha / a, -2 * math.cos(w0), 1 - alpha / a)
    w = 2 * math.pi * at / rate
    z1, z2 = complex(math.cos(w), -math.sin(w)), complex(math.cos(2 * w), -math.sin(2 * w))
    return 20 * math.log10(abs((b[0] + b[1] * z1 + b[2] * z2) / (c[0] + c[1] * z1 + c[2] * z2)))


def quiet_room(heard, rate: int = RATE) -> dict | None:
    """The room's own steady noise, from a stretch with nothing playing: {"rms": how loud, "bands": how loud
    around each of BANDS}. Goes by the usual moment, not the loudest, so a word spoken meanwhile changes little."""
    import numpy as np
    heard = np.asarray(heard, dtype=np.float64)
    frame = int(0.05 * rate)
    if len(heard) < 8 * frame:
        return None
    heard = heard - np.mean(heard)
    count = len(heard) // frame
    frames = heard[:count * frame].reshape(count, frame)
    loud = np.sqrt(np.mean(frames ** 2, axis=1))
    usual = frames[np.argsort(loud)[:max(4, count // 2)]]         # the quieter half of the moments: the steady part
    spectrum = np.mean(np.abs(np.fft.rfft(usual * np.hanning(frame), axis=1)) ** 2, axis=0) / (np.sum(np.hanning(frame) ** 2) * frame / 2)
    freq = np.fft.rfftfreq(frame, 1 / rate)
    bands = []
    for centre in BANDS:
        low, high = centre / 2 ** (1 / 6), centre * 2 ** (1 / 6)
        inside = (freq >= low) & (freq < high)
        # a third of an octave may be narrower than one step of this short look: then take the nearest step's share of it
        power = float(np.sum(spectrum[inside])) if inside.any() else float(spectrum[int(np.argmin(np.abs(freq - centre)))]) * (high - low) / (rate / frame)
        bands.append(math.sqrt(max(power, 1e-30)))
    # How loud: from those quieter moments too. The middle of all moments would be the voice itself once someone
    # talks for more than half of the time. "steady" says whether the room was the same all the way through.
    ranked = np.sort(loud)
    low, high = float(ranked[int(0.1 * (count - 1))]), float(ranked[int(0.9 * (count - 1))])
    return {"rms": float(np.sqrt(np.mean(usual ** 2))), "bands": bands, "steady": high <= max(low, 1e-9) * STEADY}


def response(sent, heard, rate: int = RATE, quiet: dict | None = None) -> dict | None:
    """From the sweep as sent and as heard: {"bands": how loud each of BANDS is in dB, "level": the loudness
    in the range of voices in dB, "late_ms": when the sound arrives}. None when nothing was heard.
    With `quiet` (see quiet_room) it also says which pitches don't stand clear of the room's steady noise
    ("unsure": places in BANDS) and how much of the sweep was covered by other noise ("other": a share, 0 to 1)."""
    import numpy as np
    sent, heard = np.asarray(sent, dtype=np.float64), np.asarray(heard, dtype=np.float64)
    if not len(sent) or not len(heard) or np.max(np.abs(sent)) == 0 or np.max(np.abs(heard)) == 0:
        return None
    size = 1 << int(np.ceil(np.log2(len(sent) + len(heard))))
    a, b = np.fft.rfft(sent, size), np.fft.rfft(heard - np.mean(heard), size)
    power = np.abs(a) ** 2
    answer = np.fft.irfft(np.conj(a) * b / (power + 1e-4 * np.max(power)), size)      # how the speaker and the room answer a single click
    span = int(1.2 * rate)
    first = int(np.argmax(np.abs(answer[:span])))
    floor = float(np.median(np.abs(answer[:span]))) + 1e-15
    if abs(answer[first]) < 12 * floor:
        return None                                     # the sweep did not stand out from the room's noise
    # Clear enough to time the speaker by, with nothing else to go on? Then the spike must tower over the room's
    # noise and be the only one of its kind: talk, clicks and hiss alone never made one like that in trials.
    rest = np.abs(np.concatenate((answer[:max(0, first - int(0.05 * rate))], answer[first + int(0.05 * rate):span])))
    clear = bool(abs(answer[first]) >= CLEAR_FLOOR * floor and abs(answer[first]) >= CLEAR_ALONE * (float(np.max(rest)) if len(rest) else 0.0))
    start, length = max(0, first - int(0.002 * rate)), int(0.25 * rate)
    part = answer[start:start + length].copy()
    fade = int(0.1 * rate)
    part[-fade:] *= 0.5 * (1 + np.cos(np.linspace(0, np.pi, fade)))     # the echoes of the first quarter second count, fading out
    spectrum = np.abs(np.fft.rfft(part, 32768)) ** 2
    freq = np.fft.rfftfreq(32768, 1 / rate)
    bands = []
    for centre in BANDS:
        inside = (freq >= centre / 2 ** (1 / 6)) & (freq < centre * 2 ** (1 / 6))
        bands.append(10 * math.log10(float(np.mean(spectrum[inside])) + 1e-30))
    voices = [v for c, v in zip(BANDS, bands) if 450 <= c <= 2300]
    out = {"bands": [round(v, 2) for v in bands], "level": round(sum(voices) / len(voices), 2), "late_ms": round(first * 1000 / rate, 1), "clear": clear}
    if quiet:
        top = float(np.max(np.abs(sent)))                           # the sweep is one tone: its loudness at every pitch
        out["unsure"] = [i for i, v in enumerate(bands)
                         if 20 * math.log10(max(1e-15, 10 ** (v / 20) * top / math.sqrt(2)) / max(1e-15, quiet["bands"][i])) < CLEAR_DB]
        # What would the microphone have heard from the speaker alone? The first 0.4 s of the room's answer says.
        alone = np.zeros(size)
        keep = int(0.4 * rate)
        alone[start:start + keep] = answer[start:start + keep]
        explained = np.fft.irfft(a * np.fft.rfft(alone), size)[:len(heard)]
        left = heard - np.mean(heard) - explained                   # what the speaker doesn't explain: the room's noise, and anything else
        sounding = np.nonzero(np.abs(sent) > 0.02 * top)[0]
        begin, end = int(sounding[0]) + first, min(len(heard), int(sounding[-1]) + first)
        frame = int(0.05 * rate)
        moments = [(float(np.sqrt(np.mean(left[at:at + frame] ** 2))), float(np.sqrt(np.mean(explained[at:at + frame] ** 2))))
                   for at in range(begin, end - frame, frame)]
        # The room's steady noise: as it was listened to beforehand, or the calmest moments of this very sweep if
        # those are quieter. So a voice that talked all through the listening doesn't pass for the room.
        floor = quiet["rms"]
        if len(moments) >= 10:
            floor = min(floor, sorted(m[0] for m in moments)[len(moments) // 5])
        covered = total = 0
        for noise, own in moments:
            total += 1
            if noise > floor * 10 ** (LOUDER_DB / 20) and noise > own * 10 ** (BESIDE_DB / 20):
                covered += 1
        out["other"] = round(covered / total, 3) if total else 0.0
    return out


def _smooth(values: list[float], reach: int = 3) -> list[float]:
    """The trend of a curve: each point becomes the middle value of its neighbourhood, an octave each way."""
    out = []
    for i in range(len(values)):
        near = sorted(values[max(0, i - reach):i + reach + 1])
        out.append(near[len(near) // 2])
    return out


def design(bands: list[float], like: list[float] | None = None, skip=()) -> list[list[float]]:
    """The filters for one speaker, as [[pitch in Hz, sharpness, dB], ...], at most MOST_FILTERS.
    `bands` is the speaker's own curve from `response`. `like` is the curve of the speaker it should sound like
    (the front one); without it only the room's booming low notes are turned down. `skip` names the places in
    BANDS that could not be heard clear of the room's noise: nothing is done about those."""
    middle = sorted(v for c, v in zip(BANDS, bands) if 300 <= c <= 3000)
    own = [v - middle[len(middle) // 2] for v in bands]             # the curve around its own usual loudness
    lowest = 0
    for i in range(len(BANDS) - 1, -1, -1):                         # below where the speaker gives up, nothing is asked of it
        if BANDS[i] < 300 and own[i] < -10:
            lowest = i + 1
            break
    trend = _smooth(own)
    wish = None
    if like is not None:
        other = sorted(v for c, v in zip(BANDS, like) if 300 <= c <= 3000)
        wish = [v - other[len(other) // 2] for v in like]
    wrong = []
    for i, centre in enumerate(BANDS):
        if i < lowest or centre > 8500 or i in skip:
            wrong.append(0.0)
        elif centre <= 250:                                         # a booming note: more than its neighbours, or a bass
            wrong.append(max(0.0, own[i] - trend[i], own[i] - 4.0))  # that towers over the voices. Some lift down there is wanted.
        elif wish is not None:
            wrong.append(own[i] - wish[i])                          # brighter or duller than the front speaker there
        else:                                                       # the front speaker itself: one pitch that rings out over
            ring = own[i] - trend[i]                                # its neighbours. That is the speaker or the room, and it
            wrong.append(ring if ring >= RING else 0.0)             # muddies voices. A dip is left alone, and so is a broad
                                                                    # slope: that may just as well be the microphone's own colour.
    filters: list[list[float]] = []
    for _ in range(MOST_FILTERS):
        worst = max(range(len(BANDS)), key=lambda i: abs(wrong[i]))
        if abs(wrong[worst]) < WORTH:
            break
        beside = [wrong[i] for i in (worst - 1, worst + 1) if 0 <= i < len(BANDS)]
        wide = all(v * wrong[worst] > 0 and abs(v) >= abs(wrong[worst]) / 2 for v in beside)
        q = 1.4 if wide else 3.0                                    # a broad slope, or one note
        gain = max(DEEPEST if BANDS[worst] <= 250 or wish is not None else RING_DEEPEST, min(HIGHEST, -wrong[worst]))
        filters.append([round(BANDS[worst], 1), q, round(gain, 1)])
        wrong = [w + peaking_db(BANDS[worst], q, gain, c) for w, c in zip(wrong, BANDS)]
        # Where only too much counts (the low notes, and everything on the front speaker), the little a cut takes from
        # the pitches beside it is not made up for with a lift.
        wrong = [max(0.0, w) if c <= 250 or wish is None else w for w, c in zip(wrong, BANDS)]
        if gain in (DEEPEST, HIGHEST, RING_DEEPEST):
            wrong[worst] = 0.0                                      # as far as it may go there: don't come back for more
    return sorted(filters)


def after(bands: list[float], filters: list[list[float]]) -> list[float]:
    """The speaker's curve with its filters in place."""
    return [v + sum(peaking_db(f, q, g, c) for f, q, g in filters) for v, c in zip(bands, BANDS)]


def volumes(levels: dict[str, float], most_cut_db: float = 12.0) -> tuple[dict[str, float], list[str]]:
    """Volume settings (0 to 1) that make every speaker as loud as the quietest one, from their loudness in dB at
    full volume. A speaker far quieter than the rest can't be made up for: the others are turned down by at most
    `most_cut_db`, and it is named in the second answer so its own volume knob can be turned up."""
    if not levels:
        return {}, []
    loud = sorted(levels.values())
    aim = max(loud[0], loud[len(loud) // 2] - most_cut_db)
    out = {name: round(min(1.0, 10 ** ((aim - level) / 20)) ** (1 / 3), 2) for name, level in levels.items()}     # the volume scale is cubic
    return out, [name for name, level in levels.items() if level < aim - 1.0]


def headroom_db(filters: list[list[float]]) -> float:
    """How much quieter a speaker must be fed so that its filters can never push the sound past full scale."""
    return max([0.0] + [g for _, _, g in filters])


def tune(speakers: list[dict], curves: dict[str, list[float]], levels: dict[str, float], set_loudness: bool = True,
         unsure: dict[str, list[int]] | None = None) -> tuple[list[dict], list[str]]:
    """Puts what was measured to use: each speaker gets its filters ("eq") and, when `set_loudness`, its volume, so that
    all are equally loud. `curves` and `levels` are per speaker, as `response` gave them, the level at full volume.
    Gives the new list of speakers and the ones that are too quiet to be matched. A subwoofer is left as it is:
    a sweep through a small microphone says little about it."""
    subs = {s["sink"] for s in speakers if s.get("role") == "sub"}
    front = next((s["sink"] for s in speakers if s.get("role") in ("front", "front_left") and s["sink"] in curves), None)
    out, loud = [], {}
    # The front speaker first: its booming low notes and any pitch that rings. The others are then brought towards
    # how the front sounds with that put right, so they are not made to ring along with it.
    aim = after(curves[front], design(curves[front], None, set((unsure or {}).get(front, ())))) if front is not None else None
    for s in speakers:
        s = dict(s)
        if s["sink"] in curves and s["sink"] not in subs:
            skip = set((unsure or {}).get(s["sink"], ())) | set((unsure or {}).get(front, ()))
            s["eq"] = design(curves[s["sink"]], None if s["sink"] == front or front is None else aim, skip)
            if s["sink"] in levels:                     # how loud it will be with its filters in place
                def voices(curve):
                    part = [v for c, v in zip(BANDS, curve) if 450 <= c <= 2300]
                    return sum(part) / len(part)
                curve = curves[s["sink"]]
                loud[s["sink"]] = levels[s["sink"]] + voices(after(curve, s["eq"])) - voices(curve) - headroom_db(s["eq"])
        out.append(s)
    quiet: list[str] = []
    if set_loudness and loud:
        settings, quiet = volumes(loud)
        for s in out:
            if s["sink"] in settings:
                s["volume"] = max(0.1, settings[s["sink"]])
    return out, quiet
