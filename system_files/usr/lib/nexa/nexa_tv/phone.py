"""Pairing and permissions for phones used as a remote."""
from __future__ import annotations

import hashlib
import hmac
import io
import secrets
import socket
import time

from .store import Throttle

CODE_LIFE = 180


class Pairing:
    def __init__(self, store, clock=time.monotonic):
        self.store, self.clock = store, clock
        self.code: str | None = None
        self.expires = 0.0
        self.throttle = Throttle(5, 60, clock)

    def open(self) -> str:
        """Start accepting one new phone, for three minutes."""
        self.code = f"{secrets.randbelow(10**6):06d}"
        self.expires = self.clock() + CODE_LIFE
        return self.code

    def close(self) -> None:
        self.code = None

    def claim(self, code: str, name: str) -> str:
        """Swap the code for a lasting key. Raises ValueError with the reason."""
        if self.throttle.wait():
            raise ValueError(f"Too many wrong codes. Try again in {self.throttle.wait()} seconds.")
        if not self.code or self.clock() > self.expires:
            raise ValueError("Open Settings, then Phone remote on the TV to get a code.")
        ok = hmac.compare_digest(str(code), self.code)
        self.throttle.record(ok)
        if not ok:
            raise ValueError("That code doesn't match the one on the TV.")
        self.close()
        key = secrets.token_urlsafe(32)
        name = "".join(c for c in str(name) if c.isprintable()).strip()[:40] or "Phone"
        self.store.data["remotes"].append({
            "id": secrets.token_hex(4), "name": name, "added": time.strftime("%Y-%m-%d"),
            "key": hashlib.sha256(key.encode()).hexdigest()})
        self.store.save()
        return key

    def check(self, key: str) -> dict | None:
        digest = hashlib.sha256(str(key).encode()).hexdigest()
        return next((r for r in self.store.data["remotes"] if hmac.compare_digest(r["key"], digest)), None)


def lan_address() -> str | None:
    """This PC's address on the home network. Nothing is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            address = s.getsockname()[0]
        except OSError:
            return None
    return None if address.startswith("127.") else address


def qr_svg(text: str) -> str:
    import qrcode
    from qrcode.image.svg import SvgPathImage
    code = qrcode.QRCode(border=3, error_correction=qrcode.constants.ERROR_CORRECT_M)
    code.add_data(text)
    out = io.BytesIO()
    code.make_image(image_factory=SvgPathImage).save(out)
    return out.getvalue().decode()
