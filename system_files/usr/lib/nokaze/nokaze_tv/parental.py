"""Rules for kids' profiles: which apps, how long, and not after bedtime."""
from __future__ import annotations

from datetime import datetime
from urllib.parse import urlsplit


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    h, m = int(h), int(m)
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError("time out of range")
    return h * 60 + m


def in_bedtime(bedtime: dict | None, now: datetime) -> bool:
    if not bedtime:
        return False
    start, end = _minutes(bedtime["start"]), _minutes(bedtime["end"])
    t = now.hour * 60 + now.minute
    if start == end:
        return False
    return start <= t < end if start < end else (t >= start or t < end)


def day(now: datetime) -> str:
    return now.strftime("%Y-%m-%d")


def used_seconds(data: dict, pid: str, now: datetime) -> int:
    return data["usage"].get(day(now), {}).get(pid, 0)


def remaining_seconds(data: dict, profile: dict, now: datetime) -> int | None:
    """None means no limit."""
    limit = profile.get("daily_minutes")
    if not profile.get("kid") or not limit:
        return None
    bonus = data["bonus"].get(day(now), {}).get(profile["id"], 0)
    return max(0, limit * 60 + bonus - used_seconds(data, profile["id"], now))


def add_usage(data: dict, pid: str, seconds: int, now: datetime) -> None:
    today = day(now)
    for table in ("usage", "bonus"):
        data[table] = {d: v for d, v in data[table].items() if d == today}
    data["usage"].setdefault(today, {})
    data["usage"][today][pid] = data["usage"][today].get(pid, 0) + seconds


def add_bonus(data: dict, pid: str, seconds: int, now: datetime) -> None:
    table = data["bonus"].setdefault(day(now), {})
    table[pid] = table.get(pid, 0) + seconds


def app_allowed(profile: dict, app: dict) -> bool:
    if not profile.get("kid"):
        return True
    return app["id"] in (profile.get("allowed_apps") or [])


def blocked_reason(data: dict, profile: dict, app: dict | None, now: datetime) -> str | None:
    """Why this can't be used right now, in words for the screen. None if it can."""
    if not profile.get("kid"):
        return None
    if app is not None and not app_allowed(profile, app):
        return f"{app['name']} isn't on {profile['name']}'s list."
    if in_bedtime(profile.get("bedtime"), now):
        return f"It's bedtime. Apps open again at {friendly_time(profile['bedtime']['end'])}."
    if remaining_seconds(data, profile, now) == 0:
        return "Today's screen time is used up."
    return None


def friendly_time(hhmm: str) -> str:
    m = _minutes(hhmm)
    hour = m // 60 % 12 or 12
    return f"{hour}:{m % 60:02d} {'AM' if m < 720 else 'PM'}"


def url_allowed(url: str, domains: list[str]) -> bool:
    """Keep a kid's web app on its own site (and its sign-in pages)."""
    parts = urlsplit(url)
    if url in ("about:blank", ""):
        return True
    if parts.scheme != "https" or not parts.hostname:
        return False
    host = parts.hostname.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)
