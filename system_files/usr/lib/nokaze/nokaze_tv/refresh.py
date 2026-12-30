"""Pick a screen refresh rate that a video's frame rate divides into evenly."""
from __future__ import annotations

# Standard frame rates. NTSC rates are written as exact fractions.
STANDARD = [24000 / 1001, 24, 25, 30000 / 1001, 30, 48, 50, 60000 / 1001, 60,
            100, 120000 / 1001, 120]
EXACT = 0.0004   # tells 23.976 and 24 apart
CLOSE = 0.0015   # accepts 23.976 on a 120.000 Hz screen (one repeated frame about every 40 s)


def snap_fps(measured: float) -> float | None:
    """Snap a measured rate to a standard one. None if it is not close to any."""
    if not measured or measured < 10:
        return None
    best = min(STANDARD, key=lambda s: abs(s - measured) / s)
    return best if abs(best - measured) / best < 0.02 else None


def fits(refresh_hz: float, fps: float, tolerance: float) -> bool:
    ratio = refresh_hz / fps
    n = round(ratio)
    return n >= 1 and abs(ratio - n) / n <= tolerance


def choose_mode(modes: list[dict], current: dict, fps: float, exact: bool = False,
                ceiling: int | None = None) -> dict | None:
    """Return the mode to switch to, or None to leave the screen alone.

    Switching makes most TVs go black for a second or two, so the current mode
    is kept whenever it already fits. `exact` also fixes the tiny 24/23.976 gap.
    `ceiling` is the fastest rate known to work (in thousandths of a hertz). A TV
    can list faster ones that the cable can't carry, so those are left alone.
    """
    hz = lambda m: m["refresh"] / 1000
    same = [m for m in modes if m["width"] == current["width"] and m["height"] == current["height"]
            and (ceiling is None or m["refresh"] <= ceiling * 1.001)]
    if fits(hz(current), fps, EXACT if exact else CLOSE):
        return None
    for tolerance in (EXACT, CLOSE):
        good = [m for m in same if fits(hz(m), fps, tolerance)]
        if good:
            best = max(good, key=hz)
            return None if best["refresh"] == current["refresh"] else best
    return None


def best_mode(modes: list[dict]) -> dict | None:
    """The mode the home screen and games use: most pixels up to 4K, then fastest."""
    usable = [m for m in modes if m["width"] <= 4096 and m["height"] <= 2160] or modes
    if not usable:
        return None
    # Prefer 3840 wide over the 4096 cinema mode, which most TVs letterbox.
    return max(usable, key=lambda m: (m["width"] <= 3840, m["width"] * m["height"], m["refresh"]))


def ui_scale(mode: dict) -> float:
    """Keep the interface the same physical size on 1080p, 1440p and 4K."""
    return max(1.0, round(mode["height"] / 1080 * 4) / 4)


# Picture shapes, widest first. A mode counts as a shape when it is within 3% of it.
SHAPES = [("21:9", 21.5 / 9), ("17:9", 4096 / 2160), ("16:9", 16 / 9), ("16:10", 1.6), ("3:2", 1.5), ("4:3", 4 / 3), ("5:4", 1.25)]


def shape(width: int, height: int) -> str:
    """16:9, 16:10 and so on. The plain size for a shape with no common name."""
    ratio = width / height
    name, want = min(SHAPES, key=lambda s: abs(s[1] - ratio))
    return name if abs(want - ratio) / want < 0.03 else f"{width}x{height}"


def listed(modes: list[dict], per_size: int = 5, limit: int = 60) -> list[dict]:
    """The modes to offer in Settings: every size the screen has, biggest first,
    each with its fastest few rates. Twins such as 59.94 and 60 count once, so a
    long list of 4K rates can't push the smaller sizes and other shapes out."""
    sizes: dict[tuple, dict[int, int]] = {}
    for m in modes:
        if m["height"] < 720:
            continue
        rates = sizes.setdefault((m["width"], m["height"]), {})
        whole = round(m["refresh"] / 1000)
        rates[whole] = max(rates.get(whole, 0), m["refresh"])
    out = []
    for (w, h), rates in sorted(sizes.items(), key=lambda s: (-s[0][0] * s[0][1], -s[0][0])):
        out += [{"width": w, "height": h, "refresh": r} for r in sorted(rates.values(), reverse=True)[:per_size]]
    return out[:limit]


def shapes(modes: list[dict], current: dict) -> list[dict]:
    """One mode for each shape the screen offers: the sharpest, at the fastest
    rate that is no faster than the one in use now, because a screen can list
    rates that its cable can't carry."""
    best: dict[str, dict] = {}
    top = (current.get("refresh") or 0) * 1.001
    for m in modes:
        if m["width"] > 3840 or m["height"] > 2160:
            continue
        safe = m["refresh"] <= top
        rank = (safe, m["width"] * m["height"], m["refresh"] if safe else -m["refresh"])
        name = shape(m["width"], m["height"])
        if name not in best or rank > best[name][0]:
            best[name] = (rank, m)
    order = [n for n, _ in SHAPES]
    return [{"name": n, "mode": best[n][1]} for n in sorted(best, key=lambda n: order.index(n) if n in order else 99)]
