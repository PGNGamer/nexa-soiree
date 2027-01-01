"""Keeping the speakers in time from the sound of whatever is playing.

A microphone left plugged in hears the room. Soirée also knows what it sent
to the speakers. From the two it works out how the room answers the left
sound and the right sound: when does each arrive at the microphone? Every
speaker, and every echo off a wall, shows up as a spike at the moment its
sound arrives. The speakers are told apart by what they play:

- The front speaker plays left and right as they are: its spike is the
  biggest, and it is upwards in both answers.
- With "Surround effect", the rear left speaker plays more of the left and
  the opposite of some of the right. So its spike is upwards in the left
  answer and, smaller, downwards in the right one. The rear right speaker is
  the mirror image. An echo of the front never looks like that: it is in one
  answer only.

So this needs stereo sound and "Surround effect". With one voice in the
middle, left and right are the same and nothing can be told apart; then it
says nothing and waits.

Only the arithmetic lives here; it needs numpy. `surround.py` does the
recording and `core.py` decides when to act on what this finds.
"""
from __future__ import annotations

RATE = 48000
SEGMENT = 65536                 # samples looked at together: 1.4 s, enough for speakers that are far apart in time
LEAD_MS = 150                   # how much earlier than the front speaker a rear one may be and still be found
FARTHEST_MS = 1200              # the most lateness of the front speaker that is looked for
SURE = 9.0                      # how far a spike must stand above the wobble around it
REAR = (0.6, -0.4)              # what a rear speaker plays of its own side and of the other side, with "Surround effect"
MATCH = 0.975                   # how well a spike must fit that mix to count as a rear speaker (1 is a perfect fit)


def answers(left, right, mic, rate: int = RATE):
    """How the room answers the middle and the side of the sound: (middle, side, start).
    Each is a list of values, one per sample of lateness; lateness 0 is at index `start`.
    The front speaker's spike is put at `start`. None when there is nothing to go by."""
    import numpy as np
    left, right, mic = (np.asarray(v, dtype=np.float64) for v in (left, right, mic))
    count = min(len(left), len(right), len(mic))
    if count < 3 * SEGMENT:
        return None
    left, right, mic = left[:count], right[:count], mic[:count] - np.mean(mic[:count])
    middle, side = (left + right) / 2, (left - right) / 2
    if np.sqrt(np.mean(middle ** 2)) < 1e-4 * max(1.0, np.max(np.abs(middle))) or np.max(np.abs(mic)) == 0:
        return None

    # Roughly when the front speaker arrives: line the microphone up with the middle of the sound.
    size = 1 << int(np.ceil(np.log2(count)))
    a, b = np.fft.rfft(middle, size), np.fft.rfft(mic, size)
    rough = np.fft.irfft(np.conj(a) * b / (np.abs(a) ** 2 + 1e-3 * np.mean(np.abs(a) ** 2)), size)
    span = int(FARTHEST_MS * rate / 1000)
    first = int(np.argmax(np.abs(rough[:span])))
    lead = int(LEAD_MS * rate / 1000)
    shift = first - lead                        # the microphone is moved so the front speaker sits `lead` samples in
    if shift >= 0:
        mic = mic[shift:]
    else:
        mic = np.concatenate([np.zeros(-shift), mic])
    count = min(len(middle), len(mic))
    if count < 3 * SEGMENT:
        return None

    # Exactly: what must the room do to the middle and to the side so that together they give the microphone's sound?
    window = np.hanning(SEGMENT)
    mm = ss = 0.0
    ms = mo = so = 0.0
    for at in range(0, count - SEGMENT + 1, SEGMENT // 2):
        m = np.fft.rfft(middle[at:at + SEGMENT] * window)
        s = np.fft.rfft(side[at:at + SEGMENT] * window)
        o = np.fft.rfft(mic[at:at + SEGMENT] * window)
        mm, ss, ms = mm + np.abs(m) ** 2, ss + np.abs(s) ** 2, ms + np.conj(m) * s
        mo, so = mo + np.conj(m) * o, so + np.conj(s) * o
    mm = mm + 1e-3 * np.mean(mm)
    ss = ss + 1e-3 * np.mean(ss) + 1e-6 * np.mean(mm)
    under = mm * ss - np.abs(ms) ** 2
    under = np.maximum(under, 1e-6 * mm * ss)
    freq = np.fft.rfftfreq(SEGMENT, 1 / rate)
    band = np.clip((freq - 150) / 150, 0, 1) * np.clip((9000 - freq) / 1500, 0, 1)      # voices and music, not hum or hiss
    to_middle = np.fft.irfft((ss * mo - ms * so) / under * band, SEGMENT)
    to_side = np.fft.irfft((mm * so - np.conj(ms) * mo) / under * band, SEGMENT)
    return to_middle, to_side, lead


def _outline(values):
    """How strong an answer is around each moment, whichever way it swings."""
    import numpy as np
    spectrum = np.fft.fft(values)
    half = len(values) // 2
    spectrum[1:half] *= 2
    spectrum[half + 1:] = 0
    return np.abs(np.fft.ifft(spectrum))


def find(middle, side, start: int, fill_ms: float, rate: int = RATE, avoid: dict | None = None) -> dict:
    """Reads the speakers off the room's answers. Gives {"front": sureness} and, for each rear
    speaker that can be told, {"rear_left": (ms it is late against the front, sureness)}.
    A rear speaker in time gives 0. `fill_ms` is how much later the rear speakers are fed on purpose.
    `avoid` names spikes that turned out not to be a speaker: {"rear_left": [ms, ...]}."""
    import numpy as np
    avoid = avoid or {}
    per_ms = rate / 1000
    span = int((LEAD_MS + 700) * per_ms)
    to_left, to_right = (middle + side)[:span] / 2, (middle - side)[:span] / 2      # the room's answers to left and to right
    strong = np.sqrt(_outline((middle + side) / 2)[:span] ** 2 + _outline((middle - side) / 2)[:span] ** 2)
    wobble = 1.4826 * np.median(strong) + 1e-12
    front = int(np.argmax(strong))
    out = {"front": float(strong[front] / wobble)}
    if out["front"] < SURE:
        return {}
    reach = max(1, int(0.0001 * rate))

    def spike(at: int):
        """The spike at `at`: its highest point, and (left answer, right answer) there and just beside it."""
        lo = max(0, at - reach)
        part = np.abs(to_left[lo:at + reach + 1]) + np.abs(to_right[lo:at + reach + 1])
        top = lo + int(np.argmax(part))
        return [(float(to_left[i]), float(to_right[i])) for i in (top, top - 2, top - 1, top + 1, top + 2) if 0 <= i < span]

    fl, fr = spike(front)[0]
    way = 1.0 if fl + fr >= 0 else -1.0                 # a microphone may turn the sound upside down: go by the front speaker
    own, other = REAR
    size = float(np.hypot(own, other))
    expected = front + fill_ms * per_ms                 # where a rear speaker that is in time shows up
    taken: list[int] = []
    best: dict[str, tuple[float, int]] = {}
    pair = None                                         # both rear speakers at the very same moment, right where they belong
    for at in np.argsort(strong)[::-1][:8000]:
        at = int(at)
        if strong[at] / wobble < SURE or len(taken) >= 40:
            break
        if any(abs(at - t) < 0.2 * per_ms for t in taken) or abs(at - front) < 0.6 * per_ms:
            continue                                    # the same spike a little to the side, or the front itself
        taken.append(at)
        points = [(way * l, way * r) for l, r in spike(at)]
        top = float(np.hypot(*points[0])) or 1e-12
        fits = {"rear_left": 1.0, "rear_right": 1.0}
        for left, right in points:                      # one speaker keeps its mix all across its spike; two echoes on top of each other don't
            length = float(np.hypot(left, right))
            if length < 0.5 * top:
                continue
            fits["rear_left"] = min(fits["rear_left"], (own * left + other * right) / (size * length))
            fits["rear_right"] = min(fits["rear_right"], (own * right + other * left) / (size * length))
        name = max(fits, key=fits.get)
        left, right = points[0]
        if fits[name] >= MATCH:
            if any(abs((at - expected) / per_ms - ms) <= 1.0 for ms in avoid.get(name, ())):
                continue                                # this one was tried before and was not the speaker
            if name not in best:                        # the strongest spike with that mix: echoes come later and weaker
                best[name] = (float(strong[at] / wobble), at)
        elif pair is None and left > 0 and right > 0 and 0.47 <= left / right <= 2.1 and abs(at - expected) <= 1.2 * per_ms:
            pair = (float(strong[at] / wobble), at)     # their two mixes add up to a little of left and right alike. An echo
                                                        # of one front speaker is in one answer only, so it doesn't pass for this.
    for name in ("rear_left", "rear_right"):
        if pair is not None:                            # something rear-like is where it belongs: leave well alone
            out[name] = (float((pair[1] - expected) / per_ms), pair[0])
        elif name in best:
            out[name] = (float((best[name][1] - expected) / per_ms), best[name][0])
    return out


def measure(left, right, mic, fill_ms: float, rate: int = RATE, avoid: dict | None = None) -> dict:
    """From one stretch of sound: {"front": sureness, "rear_left": (ms late, sureness), ...}, or {} when it can't tell."""
    got = answers(left, right, mic, rate)
    if not got:
        return {}
    found = find(*got, fill_ms, rate, avoid)
    import numpy as np
    count = min(len(left), len(right))
    a, b = np.asarray(left[:count], dtype=np.float64), np.asarray(right[:count], dtype=np.float64)
    if np.sqrt(np.mean((a - b) ** 2)) < 0.1 * np.sqrt(np.mean((a + b) ** 2)):
        return {k: v for k, v in found.items() if k == "front"}      # left and right are as good as the same: the rears can't be told
    return found


LEAST_MS = 8                    # a speaker less than this out of time is left alone: it can't be heard
AGREE_MS = 1.5                  # two looks count as the same finding when they are this close
BACK_MS = 3                     # after a speaker was moved, it must show up this close to where it belongs


class Keeper:
    """Decides what to do about what `measure` finds, look after look. It is careful, because a spike can
    fool it: it waits for two looks that agree, moves one speaker at a time, and then checks that the
    speaker really turned up where it belongs. If not, the move is undone and that spike is never trusted again."""

    def __init__(self, avoid: dict | None = None):
        self.avoid: dict[str, list[float]] = {k: list(v) for k, v in (avoid or {}).items()}
        self.last: dict[str, float] = {}            # what the look before found, for speakers that seemed out of time
        self.trial: tuple[str, int, int, float] | None = None       # (speaker, by how much it was moved, looks since, how strong its spike was)
        self.said: dict = {}

    def step(self, found: dict, target: float = 0.0) -> list[tuple[str, int]]:
        """Takes one look's findings. Gives the moves to make now: [(speaker, ms to add to its delay)].
        `target` is how late a rear speaker that is in time shows up: 0 with the microphone at the seat, more by the TV."""
        found = {k: ((v[0] - target, v[1]) if isinstance(v, tuple) else v) for k, v in found.items()}
        self.target = target
        if "front" not in found:
            return []                               # nothing to go by this time: keep waiting
        if self.trial:
            name, by, looks, strength = self.trial
            # The very spike that was followed must have moved along: same place as hoped, and about as strong as before.
            if name in found and abs(found[name][0]) <= BACK_MS and 0.5 * strength <= found[name][1] <= 2 * strength:
                self.trial, self.said = None, {"found": "moved", "name": name, "ms": abs(by)}
                self.last.pop(name, None)
                return []
            if name not in found and looks < 2:
                self.trial = (name, by, looks + 1, strength)    # it wasn't heard this time: look again before judging
                return []
            self.avoid.setdefault(name, []).append(float(-by) + self.target)      # the spike that led here sits where it sat
            self.trial, self.said = None, {"found": "undone", "name": name}
            self.last.pop(name, None)
            return [(name, -by)]
        for name in ("rear_left", "rear_right"):
            if name not in found:
                self.last.pop(name, None)
                continue
            late = found[name][0]
            if abs(late) < LEAST_MS:
                self.last.pop(name, None)
                continue
            if name in self.last and abs(self.last[name] - late) <= AGREE_MS:
                by = -int(round(late))
                self.trial = (name, by, 0, found[name][1])
                self.said = {"found": "trying", "name": name, "ms": abs(by)}
                self.last.pop(name, None)
                return [(name, by)]
            self.last[name] = late
        if not self.last:
            self.said = {"found": "in_time"} if any(k in found for k in ("rear_left", "rear_right")) else self.said
        return []
