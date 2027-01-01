"""Everything Nokaze TV remembers, kept in one JSON file and written safely."""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

DEFAULTS = {
    "version": 1,
    "settings": {
        "setup_done": False,
        "match_refresh": "auto",        # off | auto | exact
        "vrr": True,
        "hdr": "off",                   # off | apps | always
        "developer": False,
        "auto_update": True,            # restart by itself at night to finish an update
        "screensaver_minutes": 5,       # 0 = never
        "screen_off_minutes": 60,       # 0 = never
        "art_collection": "european",
        "art_seconds": 90,
    },
    "pin": None,
    "profiles": [],
    "custom_apps": [],
    "added": [],                        # websites chosen in the app store
    # speakers: {"sink", "label", "role", "delay_ms", "volume"}. late_ms None: not set yet, go by what the speakers say.
    "surround": {"on": False, "late_ms": None, "fill": "effect", "speakers": []},
    "assistant": None,                  # Yuki, once a parent has set her up: {"on", "url", "code", "pin"}
    "remotes": [],
    "usage": {},                        # {"2026-12-25": {"profile id": seconds}}
    "bonus": {},                        # same shape, extra seconds a parent granted
}


def hash_secret(secret: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(secret.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()
    return f"{salt}${digest}"


def check_secret(secret: str, stored: str | None) -> bool:
    if not stored:
        return False
    salt = stored.split("$", 1)[0]
    return hmac.compare_digest(hash_secret(secret, salt), stored)


class Throttle:
    """Lock guessing after a few wrong tries. Used for the PIN and phone pairing."""

    def __init__(self, tries: int = 5, lock_seconds: int = 60, clock=time.monotonic):
        self.tries, self.lock_seconds, self.clock = tries, lock_seconds, clock
        self.failures, self.locked_until = 0, 0.0

    def wait(self) -> int:
        return max(0, int(self.locked_until - self.clock() + 0.999))

    def record(self, ok: bool) -> None:
        if ok:
            self.failures = 0
            return
        self.failures += 1
        if self.failures >= self.tries:
            self.failures = 0
            self.locked_until = self.clock() + self.lock_seconds


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = copy.deepcopy(DEFAULTS)
        self.load()

    def load(self) -> None:
        for candidate in (self.path, self.path.with_suffix(".bak")):
            try:
                saved = json.loads(candidate.read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(saved, dict):
                continue
            for key, value in saved.items():
                if key == "settings" and isinstance(value, dict):
                    self.data["settings"].update(value)
                else:
                    self.data[key] = value
            return

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.data, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        if self.path.exists():
            os.replace(self.path, self.path.with_suffix(".bak"))
        os.replace(tmp, self.path)

    # Shortcuts
    @property
    def settings(self) -> dict:
        return self.data["settings"]

    def profile(self, pid: str | None) -> dict | None:
        return next((p for p in self.data["profiles"] if p["id"] == pid), None)
