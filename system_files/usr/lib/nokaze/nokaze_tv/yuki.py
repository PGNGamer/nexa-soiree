"""Yuki: the owner's own assistant, as an optional part of Soirée.

Yuki runs on a server at home, not on the TV. Soirée only opens her page, the
same one her phone and computer apps show. She is off until a parent enters her
address and confirms her safety code, and she is never shown on a kids' profile.

Her server signs its own certificate, so a browser would refuse it. Instead of
switching certificate checks off, Soirée remembers the fingerprint of the key
that signs for her and lets the browser accept that one key, in a browser
profile used for nothing else.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import re
import ssl
from urllib.parse import urlsplit

PORT = 8765         # what her installer chooses unless it is changed
APP_ID = "yuki"


class Unreachable(Exception):
    """Her server did not answer, or what answered is not her."""


def address(text: str) -> str:
    """Turns what someone typed into her full address. '192.168.1.20' is enough."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Enter the address first.")
    if "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    if parts.scheme != "https" or not parts.hostname or not re.fullmatch(r"[A-Za-z0-9.\-]+", parts.hostname):
        raise ValueError("That doesn't look like an address. Try something like 192.168.1.20.")
    try:
        port = parts.port or PORT
    except ValueError:
        raise ValueError("That port number isn't valid.") from None
    return f"https://{parts.hostname.lower()}:{port}/"


def at_home(url: str) -> bool:
    """Whether the address is on a home network. A name is taken at its word."""
    host = urlsplit(url).hostname or ""
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return True


# --- Reading a certificate without extra libraries ---------------------------

def _item(data: bytes, at: int) -> tuple[int, int, int]:
    """One piece of a certificate: where its contents start, where it ends, its kind."""
    kind, size, at = data[at], data[at + 1], at + 2
    if size & 0x80:
        count = size & 0x7F
        if not 1 <= count <= 4:
            raise ValueError("not a certificate")
        size, at = int.from_bytes(data[at:at + count], "big"), at + count
    if at + size > len(data):
        raise ValueError("not a certificate")
    return at, at + size, kind


def public_key_of(cert: bytes) -> bytes:
    """The public key part of a certificate, exactly as browsers fingerprint it."""
    try:
        start, _, kind = _item(cert, 0)                 # the certificate
        if kind != 0x30:
            raise ValueError
        at, end, kind = _item(cert, start)              # its signed part
        if kind != 0x30:
            raise ValueError
        _, _, first = _item(cert, at)
        skip = 6 if first == 0xA0 else 5                # version (if written), serial, algorithm, issuer, dates, subject
        for _ in range(skip):
            _, at, _ = _item(cert, at)
        _, stop, kind = _item(cert, at)
        if kind != 0x30 or stop > end:
            raise ValueError
        return cert[at:stop]
    except (IndexError, ValueError):
        raise ValueError("not a certificate") from None


def pin(cert: bytes) -> str:
    """What the browser is given so that it accepts this one key."""
    return base64.b64encode(hashlib.sha256(public_key_of(cert)).digest()).decode()


def safety_code(cert: bytes) -> str:
    """The short code her installer prints, for comparing by eye."""
    h = hashlib.sha256(cert).hexdigest().upper()
    return "-".join(h[i:i + 4] for i in range(0, 16, 4))


# --- Meeting her server --------------------------------------------------------

async def look(url: str, timeout: float = 8) -> dict:
    """Connects once and reports who signs for the server. Trusts nothing yet:
    the person compares the safety code before anything is saved."""
    parts = urlsplit(url)
    blind = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    blind.check_hostname = False
    blind.verify_mode = ssl.CERT_NONE
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(parts.hostname, parts.port, ssl=blind, server_hostname=parts.hostname), timeout)
    except (OSError, asyncio.TimeoutError, ssl.SSLError) as e:
        raise Unreachable("Nothing answered at that address.") from e
    try:
        chain = writer.get_extra_info("ssl_object").get_unverified_chain()
    finally:
        writer.close()
    certs = [c if isinstance(c, bytes) else ssl.PEM_cert_to_DER_cert(c) for c in chain or []]
    if not certs:
        raise Unreachable("The server didn't show a certificate.")
    signer = certs[-1]              # her server sends its own certificate, then the one that signs for it
    try:
        return {"url": url, "code": safety_code(signer), "pin": pin(signer)}
    except ValueError as e:
        raise Unreachable("The server's certificate couldn't be read.") from e


def app(saved: dict | None) -> dict | None:
    """Yuki as something Soirée can open, or None while she is off or not set up."""
    if not saved or not saved.get("on") or not saved.get("url") or not saved.get("pin"):
        return None
    return {"id": APP_ID, "name": "Yuki", "kind": "web", "url": saved["url"], "domains": [urlsplit(saved["url"]).hostname],
            "about": "Your own assistant", "assistant": True, "pin": saved["pin"]}


def browser_flags(app: dict) -> list[str]:
    """Extra browser settings for her page only: accept her key, and let her hear the microphone without a question each time."""
    return [f"--ignore-certificate-errors-spki-list={app['pin']}", "--use-fake-ui-for-media-stream"]
