"""Types keys and moves the pointer inside whichever app is open."""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger("nokaze.sink")

# name: (kernel key name, Wayland key name)
KEYS = {
    "up": ("KEY_UP", "Up"), "down": ("KEY_DOWN", "Down"),
    "left": ("KEY_LEFT", "Left"), "right": ("KEY_RIGHT", "Right"),
    "ok": ("KEY_ENTER", "Return"), "back": ("KEY_ESC", "Escape"),
    "space": ("KEY_SPACE", "space"), "backspace": ("KEY_BACKSPACE", "BackSpace"),
    "tab": ("KEY_TAB", "Tab"), "c": ("KEY_C", "c"), "f": ("KEY_F", "f"),
}


class UInputSink:
    """A virtual keyboard and mouse made by the kernel. Used on the real system."""

    def __init__(self):
        from evdev import UInput, ecodes as e
        self.e = e
        self.ui = UInput({
            e.EV_KEY: [getattr(e, k) for k, _ in KEYS.values()] + [e.BTN_LEFT, e.BTN_RIGHT],
            e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL, e.REL_HWHEEL],
        }, name="Soiree virtual input")

    async def key(self, name: str) -> None:
        code = getattr(self.e, KEYS[name][0])
        self.ui.write(self.e.EV_KEY, code, 1)
        self.ui.syn()
        await asyncio.sleep(0.02)
        self.ui.write(self.e.EV_KEY, code, 0)
        self.ui.syn()

    async def move(self, dx: float, dy: float) -> None:
        self.ui.write(self.e.EV_REL, self.e.REL_X, int(dx))
        self.ui.write(self.e.EV_REL, self.e.REL_Y, int(dy))
        self.ui.syn()

    async def click(self) -> None:
        for value in (1, 0):
            self.ui.write(self.e.EV_KEY, self.e.BTN_LEFT, value)
            self.ui.syn()
            await asyncio.sleep(0.03)

    async def scroll(self, steps: int) -> None:
        self.ui.write(self.e.EV_REL, self.e.REL_WHEEL, steps)
        self.ui.syn()


class WaylandSink:
    """Same job without kernel access, through wtype and Sway. The fallback."""

    def __init__(self, sway):
        self.sway = sway

    async def key(self, name: str) -> None:
        proc = await asyncio.create_subprocess_exec("wtype", "-s", "40", "-k", KEYS[name][1], "-s", "40")
        await proc.wait()

    async def move(self, dx, dy) -> None:
        await self.sway.run(f"seat - cursor move {int(dx)} {int(dy)}")

    async def click(self) -> None:
        await self.sway.run("seat - cursor press button1")
        await self.sway.run("seat - cursor release button1")

    async def scroll(self, steps: int) -> None:
        button = "button4" if steps > 0 else "button5"
        for _ in range(abs(steps)):
            await self.sway.run(f"seat - cursor press {button}")
            await self.sway.run(f"seat - cursor release {button}")


def make_sink(sway):
    try:
        return UInputSink()
    except Exception as e:   # no permission, no module, no evdev
        log.warning("Virtual input is unavailable (%s). Using the slower fallback.", e)
        return WaylandSink(sway)


async def type_text(text: str) -> None:
    proc = await asyncio.create_subprocess_exec("wtype", "-s", "60", "-d", "4", "--", text)
    await proc.wait()
