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
