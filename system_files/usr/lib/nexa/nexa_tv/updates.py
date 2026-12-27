"""When a downloaded update may install itself: at night, with nobody watching."""
from __future__ import annotations

import glob
import re
from datetime import datetime

NIGHT = range(3, 6)         # from 3:00 until 5:59
QUIET_SECONDS = 30 * 60     # nobody has touched a remote for this long


def sound_playing(cards: str = "/proc/asound/card*/pcm*p/sub*/status") -> bool:
    """True if any speaker or HDMI output is in use, whichever app is behind it."""
    for path in glob.glob(cards):
        try:
            with open(path) as f:
                if re.search(r"^state:\s*RUNNING", f.read(), re.M):
                    return True
        except OSError:
            pass
    return False


def why_wait(now: datetime, idle: float, app: dict | None, video: bool, installing: bool, sound: bool) -> str | None:
    """The reason not to restart now, or None if this is a good moment."""
    if now.hour not in NIGHT:
        return "not night"
    if idle < QUIET_SECONDS:
        return "someone is using it"
    if installing:
        return "apps are installing"
    if app and app["kind"] == "game":
        return "a game is open"         # it may not be saved, or may be downloading
    if video or sound:
        return "something is playing"
    return None
