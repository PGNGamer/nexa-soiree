"""Gamepads and TV remotes. Turns button presses into simple actions.

Actions: up down left right ok back home menu playpause play pause stop rewind
forward, plus pointer/scroll movement and click.

Outside games, gamepads are "grabbed" so only Nokaze TV sees them. In games they
are left alone and only a long press of the Guide button is watched.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

log = logging.getLogger("nokaze.controls")

HOLD_BACK = 0.8        # hold Back this long to go home
HOLD_GUIDE = 1.2       # in a game, hold Guide this long to go home
TRIPLE_BACK = 1.2      # or press Back three times this quickly
REPEAT_DELAY, REPEAT_RATE = 0.42, 0.11
DEADZONE = 0.22

BUS_CEC, BUS_BLUETOOTH = 0x1E, 0x05
# Bluetooth TV remotes, such as the voice remotes of Hisense TVs. Many of them
# say they are keyboards, so the name is the best clue.
REMOTE_NAME = re.compile(r"remote|hisense|vidaa|\bhs[ _-]?rc|\berf\d|\ben[23]\w|\brc\b|smart ?tv", re.I)

REMOTE_KEYS = {
    "KEY_UP": "up", "KEY_DOWN": "down", "KEY_LEFT": "left", "KEY_RIGHT": "right",
    "KEY_OK": "ok", "KEY_SELECT": "ok", "KEY_ENTER": "ok", "KEY_KPENTER": "ok",
    "KEY_EXIT": "back", "KEY_BACK": "back", "KEY_ESC": "back",
    "KEY_HOMEPAGE": "home", "KEY_HOME": "home", "KEY_ROOT_MENU": "home", "KEY_RED": "home",
    "KEY_MENU": "menu", "KEY_SETUP": "menu", "KEY_CONTEXT_MENU": "menu", "KEY_BLUE": "menu",
    "KEY_PLAYPAUSE": "playpause", "KEY_PLAY": "play", "KEY_PLAYCD": "play",
    "KEY_PAUSE": "pause", "KEY_PAUSECD": "pause", "KEY_STOP": "stop", "KEY_STOPCD": "stop",
    "KEY_REWIND": "rewind", "KEY_FASTFORWARD": "forward",
    "KEY_INFO": "menu", "KEY_CONFIG": "menu", "KEY_PROPS": "menu", "KEY_OPTION": "menu",
    "KEY_VOLUMEUP": "volume_up", "KEY_VOLUMEDOWN": "volume_down", "KEY_MUTE": "mute",
    "KEY_POWER": "power", "KEY_SLEEP": "power",
    "KEY_SUBTITLE": "captions",
}
REPEATS = {"up", "down", "left", "right", "volume_up", "volume_down"}
PAD_KEYS = {
    "BTN_SOUTH": "ok", "BTN_EAST": "back", "BTN_MODE": "home", "BTN_START": "menu",
    "BTN_NORTH": "menu", "BTN_WEST": "playpause", "BTN_TL": "rewind", "BTN_TR": "forward",
    "BTN_DPAD_UP": "up", "BTN_DPAD_DOWN": "down", "BTN_DPAD_LEFT": "left", "BTN_DPAD_RIGHT": "right",
}
ARROWS = {"up", "down", "left", "right"}


class Buttons:
    """Button timing with no hardware attached, so it can be tested.

    press/release/tick return the actions to perform.
    """

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.down: dict[str, float] = {}
        self.next_repeat: dict[str, float] = {}
        self.fired: set[str] = set()
        self.backs: list[float] = []

    def press(self, action: str, game: bool = False) -> list[str]:
        if action in self.down:
            return []
        now = self.clock()
        self.down[action] = now
        if game:
            return []                       # only a long Guide press counts, see tick
        if action in REPEATS:
            self.next_repeat[action] = now + REPEAT_DELAY
            return [action]
        if action == "back":
            return []                       # decided on release: short = back, long = home
        return [action]

    def release(self, action: str, game: bool = False) -> list[str]:
        self.next_repeat.pop(action, None)
        started = self.down.pop(action, None)
        if action in self.fired:
            self.fired.discard(action)
            return []
        if started is None or game or action != "back":
            return []
        now = self.clock()
        self.backs = [t for t in self.backs if now - t < TRIPLE_BACK] + [now]
        if len(self.backs) >= 3:
            self.backs = []
            return ["home"]
        return ["back"]

    def tick(self, game: bool = False) -> list[str]:
        now, out = self.clock(), []
        held = lambda a: now - self.down[a] if a in self.down and a not in self.fired else 0
        if game:
            if held("home") >= HOLD_GUIDE:
                self.fired.add("home")
                out.append("home")
            return out
        if held("back") >= HOLD_BACK:
            self.fired.add("back")
            out.append("home")
        for action, due in list(self.next_repeat.items()):
            if now >= due:
                self.next_repeat[action] = now + REPEAT_RATE
                out.append(action)
        return out

    def clear(self) -> None:
        self.down.clear()
        self.next_repeat.clear()
        self.fired.clear()


def curve(value: float) -> float:
    """Ignore stick drift, then ease in so small pushes move slowly."""
    size = abs(value)
    if size < DEADZONE:
        return 0.0
    scaled = (size - DEADZONE) / (1 - DEADZONE)
    return (scaled ** 1.8) * (1 if value > 0 else -1)


def classify(bustype: int, key_names: set[str], name: str = "") -> str | None:
    if bustype == BUS_CEC:
        return "remote"
    if "BTN_SOUTH" in key_names and ({"BTN_EAST", "BTN_MODE", "BTN_START"} & key_names):
        return "gamepad"
    if bustype == BUS_BLUETOOTH and key_names & REMOTE_KEYS.keys() and "BTN_LEFT" not in key_names:
        # A remote often shows up as two devices: its arrows, and its Back, Home and volume.
        typing = {"KEY_Q", "KEY_W", "KEY_E"} <= key_names
        if REMOTE_NAME.search(name) or not typing:
            return "remote"         # a real keyboard is left alone, so it can still type
    if bustype == BUS_BLUETOOTH and key_names and REMOTE_NAME.search(name):
        return "remote"             # a part of the remote with only its own special buttons
    return None


def button_id(scan: int | None, code: int) -> str:
    """A name for one physical button. The scan number tells apart buttons that
    Linux has no name for, such as a remote's YouTube or Netflix button."""
    return f"s{scan:x}" if scan else f"k{code}"


class Controls:
    """Watches real devices, including ones plugged in or paired later."""

    def __init__(self, on_action, on_pointer, on_scroll, mode, custom=dict):
        self.on_action, self.on_pointer, self.on_scroll, self.mode = on_action, on_pointer, on_scroll, mode
        self.custom = custom            # the owner's own choices: {button id: action}
        self.devices: dict[str, dict] = {}
        self.learning: asyncio.Future | None = None
        self.last_button: dict | None = None

    async def learn(self, seconds: float = 15) -> dict | None:
        """Wait for the next button press on any remote, and report which button it was."""
        self.learning = asyncio.get_running_loop().create_future()
        try:
            return await asyncio.wait_for(self.learning, seconds)
        except asyncio.TimeoutError:
            return None
        finally:
            self.learning = None

    def remote_action(self, entry, code: int, names, pressed: bool) -> str | None:
        """What a remote's button does, after the owner's own choices."""
        button = button_id(entry.pop("scan", None), code)
        if pressed:
            self.last_button = {"id": button, "name": names[0] if names else f"button {code}"}
            if self.learning and not self.learning.done():
                self.learning.set_result(self.last_button)
                entry["skip"].add(code)
                return None
        elif code in entry["skip"]:
            entry["skip"].discard(code)
            return None
        chosen = self.custom().get(button)
        if chosen:
            return None if chosen == "none" else chosen
        return next((REMOTE_KEYS[n] for n in names if n in REMOTE_KEYS), None)

    def listing(self) -> list[dict]:
        return [{"name": d["dev"].name, "kind": d["kind"]} for d in self.devices.values()]

    async def run(self) -> None:
        try:
            import evdev  # noqa: F401
        except ImportError:
            log.warning("evdev is missing, so gamepads and TV remotes won't work")
            return
        while True:
            try:
                self._scan()
            except Exception:
                log.exception("Looking for controllers failed")
            await asyncio.sleep(2)

    def _scan(self) -> None:
        import evdev
        from evdev import ecodes as e
        for path in evdev.list_devices():
            if path in self.devices:
                continue
            try:
                dev = evdev.InputDevice(path)
            except OSError:
                continue
            names = set()
            for code in dev.capabilities().get(e.EV_KEY, []):
                name = e.BTN.get(code) or e.KEY.get(code) or ()
                names.update([name] if isinstance(name, str) else name)
            kind = classify(dev.info.bustype, names, dev.name)
            if not kind:
                dev.close()
                continue
            log.info("Found %s: %s", kind, dev.name)
            entry = {"dev": dev, "kind": kind, "buttons": Buttons(), "grabbed": False,
                     "axes": {}, "stick": [0.0, 0.0, 0.0, 0.0], "game": False, "skip": set()}
            self.devices[path] = entry
            entry["tasks"] = [asyncio.create_task(self._read(path, entry)),
                              asyncio.create_task(self._pulse(path, entry))]

    def _update_grab(self, entry) -> bool:
        """Hand gamepads over to a game, and take them back afterwards."""
        game = entry["kind"] == "gamepad" and self.mode() == "game"
        if entry["game"] != game:
            entry["game"] = game
            entry["buttons"].clear()
            entry["stick"] = [0.0] * 4
        if entry["grabbed"] == game:
            try:
                entry["dev"].ungrab() if game else entry["dev"].grab()
                entry["grabbed"] = not game
            except OSError:
                pass
        return game

    async def _emit(self, actions) -> None:
        for action in actions:
            await self.on_action(action)

    async def _read(self, path, entry) -> None:
        from evdev import ecodes as e
        dev, buttons = entry["dev"], entry["buttons"]
        table = REMOTE_KEYS if entry["kind"] == "remote" else PAD_KEYS
        self._update_grab(entry)
        try:
            async for ev in dev.async_read_loop():
                game = self._update_grab(entry)
                if ev.type == e.EV_MSC and ev.code == e.MSC_SCAN:
                    entry["scan"] = ev.value
                elif ev.type == e.EV_KEY and ev.value in (0, 1):
                    names = e.BTN.get(ev.code) or e.KEY.get(ev.code) or ()
                    names = [names] if isinstance(names, str) else list(names)
                    if entry["kind"] == "remote":
                        action = self.remote_action(entry, ev.code, names, bool(ev.value))
                    else:
                        action = next((table[n] for n in names if n in table), None)
                    if action:
                        await self._emit(buttons.press(action, game) if ev.value
                                         else buttons.release(action, game))
                elif ev.type == e.EV_ABS and entry["kind"] == "gamepad":
                    await self._axis(entry, ev, game)
        except OSError:
            pass
        except Exception:
            log.exception("Reading %s failed", dev.name)
        log.info("Lost %s", dev.name)
        self.devices.pop(path, None)
        entry["tasks"][1].cancel()
        try:
            dev.close()
        except OSError:
            pass

    async def _axis(self, entry, ev, game) -> None:
        from evdev import ecodes as e
        buttons = entry["buttons"]
        if ev.code in (e.ABS_HAT0X, e.ABS_HAT0Y):
            low, high = ("left", "right") if ev.code == e.ABS_HAT0X else ("up", "down")
            for name, on in ((low, ev.value < 0), (high, ev.value > 0)):
                await self._emit(buttons.press(name, game) if on else buttons.release(name, game))
            return
        slot = {e.ABS_X: 0, e.ABS_Y: 1, e.ABS_RX: 2, e.ABS_RY: 3}.get(ev.code)
        if slot is None or game:
            return
        info = entry["axes"].setdefault(ev.code, entry["dev"].absinfo(ev.code))
        middle, half = (info.max + info.min) / 2, (info.max - info.min) / 2 or 1
        entry["stick"][slot] = curve((ev.value - middle) / half)

    async def _pulse(self, path, entry) -> None:
        """Runs 60 times a second for held buttons and stick movement."""
        scrolled = 0.0
        while path in self.devices:
            game = self._update_grab(entry)
            await self._emit(entry["buttons"].tick(game))
            x, y, _, ry = entry["stick"]
            if (x or y) and not game:
                await self.on_pointer(x * 22, y * 22)
            if ry and not game:
                scrolled -= ry * 0.35
                if abs(scrolled) >= 1:
                    await self.on_scroll(int(scrolled))
                    scrolled -= int(scrolled)
            await asyncio.sleep(1 / 60)
