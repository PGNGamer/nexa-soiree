"""The heart of Nokaze TV: profiles, apps, the screen, and who may do what."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import signal
import socket
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from . import cdp, hardware, live, parental, phone, refresh, sink, surround, system, tone, tvmode, updates, yuki
from .art import COLLECTIONS, Art
from .controls import Controls
from .icons import Icons
from .store import Store, Throttle, check_secret, hash_secret
from .sway import Sway

log = logging.getLogger("nokaze.core")
HERE = Path(__file__).parent
CHROME = "com.google.Chrome"
COLORS = ["#d8b26a", "#7fb4c9", "#c98a7f", "#94b98a", "#a99bd1", "#cfcfc4"]
HOME, APP = "home", "app"            # Sway workspaces
MEASURE_PASSES = 3              # measuring with a microphone: once to set everything, then up to twice more to check the timing
CLOSE_ENOUGH_MS = 3             # speakers this close together in time are left alone: Bluetooth speakers wobble by about that much
APP_ERRORS = (aiohttp.ClientError, ConnectionError, asyncio.TimeoutError, OSError, KeyError, ValueError)


class Refused(Exception):
    """An answer of 'no' that is safe to show on screen."""


def descends_from(pid: int, ancestor: int) -> bool:
    for _ in range(12):
        if pid == ancestor:
            return True
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return False
        if pid <= 1:
            return False
    return False


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Core:
    def __init__(self, data_dir: Path, cache_dir: Path, config: dict | None = None):
        config = config or {}
        self.data_dir, self.cache_dir = Path(data_dir), Path(cache_dir)
        self.store = Store(self.data_dir / "state.json")
        self.sway = Sway(config.get("swaysock"))
        self.sink = None
        self.art = Art(self.cache_dir / "art", HERE / "art", **({"api": config["art_api"]} if "art_api" in config else {}))
        self.art.collection = self.store.settings["art_collection"]
        self.icons = Icons(self.cache_dir / "icons", allow_http=bool(config.get("test")))
        self.pairing = phone.Pairing(self.store)
        self.pin_throttle = Throttle(5, 60)
        self.controls = Controls(self.action, self.pointer, self.scroll, self.mode,
                                 lambda: self.store.data.get("buttons", {}))
        # How to start each kind of app. Tests replace these.
        self.web_command = config.get("web_command", ["flatpak", "run", CHROME])
        self.web_data = Path(config.get("web_data", Path.home() / f".var/app/{CHROME}/nokaze")).expanduser()
        # Packages that came with the system, so they are never installed or listed as missing.
        # The Raspberry Pi image has the web player this way.
        self.built_in = set(config.get("built_in", []))
        self.native_command = config.get("native_command", lambda app: [
            "flatpak", "run", *[f"--env={e}" for e in app.get("hdr_env", []) if self.wants_hdr(app)], app["flatpak"]])
        self.shell_command = config.get("shell_command")
        self.product = json.loads((HERE / "product.json").read_text())
        # An app with no version for this kind of processor is left out of the store.
        self.machine = config.get("machine") or os.uname().machine
        self.catalog = [a for a in json.loads((HERE / "apps.json").read_text())
                        if self.machine in a.get("only", [self.machine])]

        self.tv_clients: set = set()
        self.phones: dict = {}
        self.shell = None
        self.profile_id: str | None = None
        self.running: dict | None = None
        self.opening: str | None = None
        self.failed: dict | None = None         # the last app that closed before its window came
        self.surround = surround.Surround(system.run, self.cache_dir / "sounds")
        self.listening: dict | None = None      # which speaker the microphone is listening to now
        self.watch_next: float | None = None    # when the room is listened to next, to keep the speakers in time
        self.watch_last: dict | None = None     # what the last such look found
        self.keeper: tuple | None = None        # (the speakers it is for, the live.Keeper that decides what to do)
        self.watch_log: list[dict] = []         # the last looks, for the "What it heard" page
        self.calling: dict[str, tuple[float, float]] = {}      # Bluetooth speaker -> (when to call it next, how long to wait after that)
        self.present_before: set = set()      # the speakers that were there at the last look; none at first, so at start all have "come back"
        self.returned: dict = {}              # Bluetooth speakers that came back and are waiting for their chime: when each came
        self.chimed = None                     # what the last chime found, for the screen
        self.front = HOME
        self.jobs: dict[str, float] = {}
        self.installed: set[str] = set()
        self.net: dict = {"online": False}
        self.os: dict = {"supported": False}
        self.saver = False
        self.screen_off = False
        self.last_input = time.monotonic()
        self.pointer_used = 0.0
        self.home_mode: dict | None = None
        self.own_mode: dict[str, dict] = {}     # what each screen showed before anything was changed
        self.screen_info: dict | None = None
        self.trying: asyncio.Task | None = None
        self.specs = hardware.Specs()
        # Which way Sway draws. HDR needs "vulkan". Read by nokaze-session at start.
        self.renderer_file = self.data_dir / "renderer"
        self.renderer = os.environ.get("NOKAZE_RENDERER") or "gles2"
        self.hdr_trial = False
        self.video = {"playing": False}
        self.fps_seen: list[float] = []
        self.warned: set = set()
        self.found: dict[str, dict] = {}
        self.key = secrets.token_urlsafe(24)
        self.tasks: set = set()
        self._launch_lock = asyncio.Lock()

        people = self.store.data["profiles"]
        if len(people) == 1:
            self.profile_id = people[0]["id"]

    # Small helpers ----------------------------------------------------------

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)

        def done(t):
            self.tasks.discard(t)
            if not t.cancelled() and t.exception():
                log.error("Background job failed", exc_info=t.exception())
        task.add_done_callback(done)
        return task

    @property
    def profile(self) -> dict | None:
        return self.store.profile(self.profile_id)

    def is_admin(self) -> bool:
        """Settings are open to everyone until a parent PIN exists."""
        if not self.store.data["pin"]:
            return True
        return bool(self.profile and not self.profile.get("kid"))

    def need_admin(self) -> None:
        if not self.is_admin():
            raise Refused("Switch to a parent's profile to change this.")

    def verify_pin(self, pin) -> None:
        if not self.store.data["pin"]:
            return
        if self.pin_throttle.wait():
            raise Refused(f"Too many wrong PINs. Try again in {self.pin_throttle.wait()} seconds.")
        ok = check_secret(str(pin or ""), self.store.data["pin"])
        self.pin_throttle.record(ok)
        if not ok:
            raise Refused("Wrong PIN.")

    def mode(self) -> str:
        """Tells the gamepad code who is in front."""
        if self.front != APP or not self.running:
            return HOME
        app = self.running["app"]
        return "game" if app.get("pad") else app["kind"]

    def apps(self) -> list[dict]:
        return self.catalog + self.store.data["custom_apps"]

    def assistant_view(self) -> dict | None:
        """What the screen may know about Yuki. `here` says whether this profile gets her button."""
        saved = self.store.data.get("assistant")
        if not saved:
            return None
        me = self.profile
        return {"on": bool(saved.get("on")), "url": saved["url"], "code": saved["code"],
                "here": bool(saved.get("on") and me and not me.get("kid"))}

    def assistant(self) -> dict | None:
        """Yuki, when a parent has set her up and switched her on. She is opened
        from her own button, so she is not in the app list or the store."""
        return yuki.app(self.store.data.get("assistant"))

    def app(self, app_id: str) -> dict:
        found = next((a for a in self.apps() if a["id"] == app_id), None)
        if not found and app_id == yuki.APP_ID:
            found = self.assistant()
        if not found:
            raise Refused("That app is no longer here.")
        return found

    def package(self, app: dict) -> str:
        return CHROME if app["kind"] == "web" else app["flatpak"]

    def visible_apps(self) -> list[dict]:
        """What the home screen shows: installed apps, and any on their way."""
        me = self.profile
        mine = [a for a in self.apps() if self.is_added(a) or (a["kind"] != "web" and self.package(a) in self.jobs)]
        return [a for a in mine if not me or parental.app_allowed(me, a)]

    def is_added(self, app: dict) -> bool:
        if app["kind"] == "web":
            return bool(app.get("custom") or app.get("assistant")) or app["id"] in self.store.data["added"]
        return app["flatpak"] in self.installed

    # What the screen shows --------------------------------------------------

    def state(self) -> dict:
        now, me, data = datetime.now(), self.profile, self.store.data
        blocked = parental.blocked_reason(data, me, None, now) if me else None
        left = parental.remaining_seconds(data, me, now) if me else None
        public = lambda p: {k: p.get(k) for k in
                            ("id", "name", "color", "kid", "allowed_apps", "daily_minutes", "bedtime")}
        app_view = lambda a: {
            "id": a["id"], "name": a["name"], "kind": a["kind"], "about": a.get("about", ""),
            "cat": a.get("cat", "Added by you"), "added": self.is_added(a),
            "icon": self.icons.view(a["id"]), "custom": bool(a.get("custom")), "installed": self.package(a) in self.installed,
            "progress": self.jobs.get(self.package(a)),
            "hz": data.get("app_hz", {}).get(a["id"]), "auto_hz": a["kind"] == "web" or bool(a.get("debug"))}
        return {
            "product": self.product,
            "clock": now.strftime("%-I:%M"), "date": now.strftime("%A, %B %-d"),
            "setup_done": data["settings"]["setup_done"],
            "profile": public(me) if me else None,
            "profiles": [public(p) for p in data["profiles"]],
            "admin": self.is_admin(), "has_pin": bool(data["pin"]),
            "blocked": blocked, "minutes_left": None if left is None else -(-left // 60),
            "apps": [app_view(a) for a in self.visible_apps()],
            "store": [app_view(a) for a in self.apps()],
            "assistant": self.assistant_view(),
            "surround": self.surround_view(), "sound": self.sound_view(),
            "running": self.running["app"]["id"] if self.running else None,
            "opening": self.opening, "front": self.front,
            "browser_ready": CHROME in self.installed, "browser_progress": self.jobs.get(CHROME),
            "settings": data["settings"], "collections": {k: v[0] for k, v in COLLECTIONS.items()},
            "net": self.net, "os": self.os, "screen": self.screen_info,
            "hdr_trial": self.hdr_trial, "saver": self.saver, "art": self.art.listing(),
            "controllers": self.controls.listing(),
            "remotes": [{k: r[k] for k in ("id", "name", "added")} for r in data["remotes"]],
        }

    async def push(self) -> None:
        await self.tell({"event": "state", "state": self.state()})
        for ws in list(self.phones):
            await self._send(ws, {"event": "state", "state": self.phone_state()})

    def phone_state(self) -> dict:
        me = self.profile
        return {"product": self.product, "profile": me["name"] if me else None, "front": self.front,
                "running": self.running["app"]["name"] if self.running else None,
                "apps": [{"id": a["id"], "name": a["name"]} for a in self.visible_apps()] if me else [],
                "pointer": self.front == APP}

    async def tell(self, message: dict) -> None:
        for ws in list(self.tv_clients):
            await self._send(ws, message)

    async def _send(self, ws, message: dict) -> None:
        try:
            await asyncio.wait_for(ws.send_json(message), 3)
        except (ConnectionError, RuntimeError, asyncio.TimeoutError):
            self.tv_clients.discard(ws)
            self.phones.pop(ws, None)

    async def toast(self, text: str) -> None:
        await self.tell({"event": "toast", "text": text})

    # Buttons ----------------------------------------------------------------

    async def touch(self) -> bool:
        """Note that someone is here. True if this press only woke the screen."""
        self.last_input = time.monotonic()
        if not (self.saver or self.screen_off):
            return False
        was_off, self.saver, self.screen_off = self.screen_off, False, False
        if was_off:
            await self.sway.run("output * power on")
        await self.push()
        return True

    async def action(self, name: str) -> None:
        if name in ("volume_up", "volume_down", "mute"):       # a remote's own volume buttons
            change = {"volume_up": ("set-volume", "-l", "1", "@DEFAULT_AUDIO_SINK@", "5%+"),
                      "volume_down": ("set-volume", "@DEFAULT_AUDIO_SINK@", "5%-"),
                      "mute": ("set-mute", "@DEFAULT_AUDIO_SINK@", "toggle")}[name]
            await system.run("wpctl", *change, timeout=3)
            return
        if await self.touch():
            return
        if name == "power":
            await self.op_power({"how": "sleep"})
            return
        if name.startswith("app:"):         # a remote's own YouTube or Netflix button
            try:
                await self.launch(name[4:])
            except Refused as e:
                await self.tell({"event": "toast", "text": str(e)})
            return
        if name == "captions":
            if self.front == APP:
                await self.sink.key("c")    # YouTube and many players switch subtitles with C
            return
        if self.front == HOME:
            await self.tell({"event": "key", "key": name})
            return
        app = self.running["app"]
        if name == "home":
            await self.go_home()
        elif name == "menu":
            await self.go_home()
            await self.tell({"event": "menu", "app": app["id"]})
        elif name in ("up", "down", "left", "right"):
            self.pointer_used = 0.0
            await self.sink.key(name)
        elif name == "ok":
            if time.monotonic() - self.pointer_used < 8:
                self.pointer_used = time.monotonic()
                await self.sink.click()
            else:
                await self.sink.key("ok")
        elif name == "back":
            await self.app_back()
        elif name in ("rewind", "forward"):
            await self.sink.key("left" if name == "rewind" else "right")
        elif name in ("playpause", "play", "pause", "stop"):
            verb = {"playpause": "play-pause", "stop": "pause"}.get(name, name)
            if (await system.run("playerctl", verb, timeout=3))[0]:
                await self.sink.key("space")

    async def app_back(self) -> None:
        page = self.running.get("page")
        if self.running["app"]["kind"] != "web" or not page:
            await self.sink.key("back")
            return
        try:
            moved = await page.back()
        except APP_ERRORS as e:
            log.info("Back fell back to Escape: %r", e)
            await self.sink.key("back")
            return
        if not moved:
            await self.go_home()

    async def pointer(self, dx: float, dy: float) -> None:
        if self.front == APP and not await self.touch():
            self.pointer_used = time.monotonic()
            await self.sink.move(dx, dy)

    async def scroll(self, steps: int) -> None:
        if self.front == APP and not await self.touch():
            await self.sink.scroll(steps)

    async def type(self, text: str) -> None:
        await self.touch()
        if self.front == HOME:
            await self.tell({"event": "text", "text": text})
            return
        page = self.running.get("page")
        try:
            if page and await page.type(text):
                return
        except APP_ERRORS:
            pass
        await sink.type_text(text)

    # Apps -------------------------------------------------------------------

    def web_folder(self, app: dict) -> Path:
        """Where the browser keeps sign-ins. Yuki has her own, because the
        browser settings that let it accept her key must not reach other sites."""
        return self.web_data / (f"{self.profile_id}-{app['id']}" if app.get("assistant") else self.profile_id)

    def web_args(self, app: dict, port: int) -> list[str]:
        folder = self.web_folder(app)
        return (yuki.browser_flags(app) if app.get("assistant") else []) + [
            f"--user-data-dir={folder}", f"--app={app['url']}", "--kiosk",
            "--ozone-platform=wayland", f"--remote-debugging-port={port}",
            "--enable-spatial-navigation", "--no-first-run", "--no-default-browser-check",
            "--hide-crash-restore-bubble", "--password-store=basic",
            "--autoplay-policy=no-user-gesture-required", "--disable-background-mode",
            "--ignore-gpu-blocklist",
            "--enable-features=AcceleratedVideoDecodeLinuxGL,AcceleratedVideoDecodeLinuxZeroCopyGL",
        ]

    async def launch(self, app_id: str) -> dict:
        app, me = self.app(app_id), self.profile
        if not me:
            raise Refused("Choose who's watching first.")
        reason = parental.blocked_reason(self.store.data, me, app, datetime.now())
        if reason:
            raise Refused(reason)
        if self.running and self.running["app"]["id"] == app_id:
            await self.show_app()
            return {"open": True}
        package = self.package(app)
        if app["kind"] == "web" and not self.is_added(app):
            raise Refused(f"Add {app['name']} from the app store first.")
        if package not in self.installed:
            if not self.net.get("online"):
                raise Refused(f"{app['name']} needs the internet the first time. Connect in Settings.")
            self.install(package, app["name"] if app["kind"] != "web" else "The web player")
            return {"installing": True}
        if self._launch_lock.locked():
            raise Refused("Another app is still opening.")
        async with self._launch_lock:
            await self.close_app()
            self.opening = app_id
            await self.push()
            port = free_port() if app["kind"] == "web" or app.get("debug") else None
            if app["kind"] == "web":
                self.web_folder(app).mkdir(parents=True, exist_ok=True)
                if app.get("tv", {}).get("zoom"):       # the browser is closed, so its settings are free
                    tvmode.set_zoom(self.web_folder(app), tvmode.hosts(app), app["tv"]["zoom"])
                command = self.web_command + self.web_args(app, port)
            else:
                self.prepare_native(app)
                command = self.native_command(app) + app.get("args", []) + \
                    ([f"--remote-debugging-port={port}"] if port else [])
            await self.prepare_screen(app)
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            with open(self.cache_dir / "app.log", "wb") as out:
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *command, stdin=asyncio.subprocess.DEVNULL, stdout=out, stderr=out,
                        start_new_session=True)
                except OSError as e:
                    self.opening = None
                    await self.push()
                    raise Refused(f"{app['name']} couldn't start.") from e
            self.running = {"app": app, "proc": proc, "port": port, "started": time.monotonic(),
                            "page": cdp.Page(port) if port else None, "seen": False}
            self.fps_seen, self.video = [], {"playing": False}
            self.spawn(self.watch(self.running))
        return {"open": True}

    def prepare_native(self, app: dict) -> None:
        """First run only: start VacuumTube with its ad blocker off. The owner can
        turn it on in the app; Nokaze TV doesn't make that choice for them."""
        if app["id"] != "youtube":
            return
        conf = Path.home() / ".var/app" / app["flatpak"] / "config/VacuumTube/config.json"
        try:
            now = json.loads(conf.read_text())
        except (OSError, ValueError):
            now = {"adblock": False, "touch_overlay": False}
        want = self.wants_hdr(app)
        if now.get("wayland_hdr") != want or not conf.exists():
            now["wayland_hdr"] = want
            conf.parent.mkdir(parents=True, exist_ok=True)
            conf.write_text(json.dumps(now, indent=4))

    async def watch(self, run: dict) -> None:
        await run["proc"].wait()
        ended = time.monotonic()
        # Some apps start a second program and let the first one end. That is
        # not closing: wait for as long as the app is listed and has a window.
        while self.running is run and run["app"]["kind"] != "web":
            if not await system.app_running(run["app"]["flatpak"]):
                break
            if time.monotonic() - ended > 25 and not await self.app_windows():
                await system.run("flatpak", "kill", run["app"]["flatpak"], timeout=8)
                break
            await asyncio.sleep(2)
        if self.running is not run:
            return
        name, quick = run["app"]["name"], not run["seen"]
        self.running, self.opening = None, None
        if quick:
            self.failed = {"app": name, "at": time.time(), "lines": system.last_lines(self.cache_dir / "app.log")}
        await self.go_home()
        if quick:
            await self.toast(f"{name} closed before it could open. The reason is under System details in Settings.")

    async def show_app(self) -> None:
        self.saver = False
        self.front = APP
        self.last_input = time.monotonic()
        await self.prepare_screen(self.running["app"])
        await self.sway.run(f"workspace {APP}")
        await self.push()

    async def go_home(self) -> None:
        if self.front == APP:
            await system.run("playerctl", "--all-players", "pause", timeout=3)
            # YouTube's app doesn't hear that request, so ask its page as well.
            page = (self.running or {}).get("page")
            if page:
                try:
                    await asyncio.wait_for(page.pause(), 4)
                except APP_ERRORS:
                    pass
        self.front = HOME
        self.fps_seen = []
        await self.sway.run(f"workspace {HOME}")
        await self.home_screen_mode()
        await self.push()

    async def close_app(self) -> None:
        run, self.running = self.running, None
        if not run:
            return
        proc = run["proc"]
        for w in await self.app_windows():
            await self.sway.run(f"[con_id={w['id']}] kill")
        try:
            await asyncio.wait_for(proc.wait(), 5)     # time to save cookies
        except asyncio.TimeoutError:
            if run["app"]["kind"] != "web" or self.web_command[0] == "flatpak":
                await system.run("flatpak", "kill", self.package(run["app"]), timeout=8)
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                    await asyncio.wait_for(proc.wait(), 4)
                except ProcessLookupError:
                    break
                except asyncio.TimeoutError:
                    continue
                break
        if self.front == APP:
            await self.go_home()

    def is_shell(self, window: dict) -> bool:
        if "127.0.0.1" in (window.get("app_id") or ""):
            return True
        return bool(self.shell and self.shell.returncode is None and descends_from(window["pid"], self.shell.pid))

    async def app_windows(self) -> list[dict]:
        try:
            return [w for w in await self.sway.windows() if not self.is_shell(w)]
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            return []

    async def on_window(self, event: dict) -> None:
        change, box = event["change"], event["container"]
        if change == "new":
            window = {"pid": box.get("pid"), "app_id": box.get("app_id")}
            if self.is_shell(window):
                await self.sway.run(f"[con_id={box['id']}] move container to workspace {HOME}; "
                                    f"[con_id={box['id']}] fullscreen enable")
                return
            if not self.running:
                await self.sway.run(f"[con_id={box['id']}] kill")
                return
            first = not self.running["seen"]
            self.running["seen"], self.opening = True, None
            await self.sway.run(f"[con_id={box['id']}] move container to workspace {APP}")
            if first or self.front == APP:
                self.front = APP
                self.saver = False
                await self.sway.run(f"workspace {APP}")
                await self.sway.run(f"[con_id={box['id']}] focus; [con_id={box['id']}] fullscreen enable")
            await self.push()
        elif change == "close" and self.running:
            left = [w for w in await self.app_windows() if w["workspace"] == APP]
            if left and not any(w["fullscreen"] for w in left):
                await self.sway.run(f"[con_id={left[-1]['id']}] fullscreen enable")

    # Installing -------------------------------------------------------------

    def install(self, package: str, name: str) -> None:
        if package not in self.jobs:
            self.jobs[package] = 0.0
            self.spawn(self._install(package, name))

    async def _install(self, package: str, name: str) -> None:
        shown = [0.0]

        def progress(value: float):
            self.jobs[package] = value
            if value - shown[0] >= 0.01:
                shown[0] = value
                self.spawn(self.push())
        await self.push()
        try:
            ok = await system.install_app(package, progress)
        finally:
            self.jobs.pop(package, None)
        self.installed = await system.installed_apps() | self.built_in
        self.spawn(self.new_icons())
        await self.push()
        await self.toast(f"{name} is ready." if ok else
                         f"{name} didn't finish installing. Check the internet connection and try again.")

    # The screen -------------------------------------------------------------

    async def home_screen_mode(self, force: bool = False) -> None:
        """The picture mode the screen asks for itself, or the one chosen in Settings.

        A faster mode is never picked automatically: screens list modes that the
        cable or the PC's port can't carry, and those give a black screen.
        """
        try:
            screen = await self.sway.screen()
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            return
        if not screen:
            return
        modes = screen.get("modes") or []
        chosen = self.store.settings.get("screen_mode")
        name, showing = screen["name"], screen.get("current_mode")
        if showing and name not in self.own_mode:
            self.own_mode[name] = {k: showing[k] for k in ("width", "height", "refresh")}
        mode = next((m for m in modes if chosen and all(m[k] == chosen[k] for k in ("width", "height", "refresh"))),
                    None) or self.own_mode.get(name)
        if mode:
            current = screen.get("current_mode") or {}
            if force or any(mode[k] != current.get(k) for k in ("width", "height", "refresh")):
                await self.sway.set_mode(name, mode)
            scale = refresh.ui_scale(mode)
            if force or abs(scale - (screen.get("scale") or 1)) > 0.01:
                await self.sway.run(f'output "{name}" scale {scale}')
            self.home_mode = mode
        if self.front == HOME:
            await self.use_hdr(self.wants_hdr(None))
        await self.read_screen()

    async def read_screen(self) -> None:
        screen = await self.sway.screen()
        if not screen:
            self.screen_info = None
            return
        modes = refresh.listed(screen.get("modes") or [])
        now = screen.get("current_mode") or {}
        self.screen_info = {"name": f"{screen.get('make', '')} {screen.get('model', '')}".strip() or screen["name"],
                            "mode": {k: now.get(k) for k in ("width", "height", "refresh")}, "modes": modes,
                            "shape": refresh.shape(now["width"], now["height"]) if now.get("height") else None,
                            "shapes": refresh.shapes(modes, now),
                            "shape_of": {f"{m['width']}x{m['height']}": refresh.shape(m["width"], m["height"]) for m in modes},
                            "hdr": bool(screen.get("hdr")), "hdr_tv": self.tv_has_hdr(screen),
                            "chosen": self.store.settings.get("screen_mode")}

    async def prepare_screen(self, app: dict) -> None:
        """Games get full speed and sharp pixels. Fixed-rate apps get their rate."""
        await self.home_screen_mode()
        screen = await self.sway.screen()
        if not screen:
            return
        name, game = screen["name"], app["kind"] == "game"
        if game:
            await self.sway.run(f'output "{name}" scale 1')
        vrr = "on" if game and self.store.settings["vrr"] else "off"
        await self.sway.run(f'output "{name}" adaptive_sync {vrr}')
        await self.use_hdr(self.wants_hdr(app))
        hz = self.store.data.get("app_hz", {}).get(app["id"])
        if hz and screen.get("current_mode"):
            mode = refresh.choose_mode(screen["modes"], screen["current_mode"], float(hz), ceiling=self.ceiling())
            if mode:
                await self.sway.set_mode(name, mode)

    def ceiling(self) -> int | None:
        """The fastest rate known to work on this screen: the home screen's."""
        return self.home_mode["refresh"] if self.home_mode else None

    # HDR ---------------------------------------------------------------------

    def tv_has_hdr(self, screen: dict) -> bool:
        return bool((screen.get("features") or {}).get("hdr")) or hardware.tv_edid(screen["name"])["hdr10"]

    def wants_hdr(self, app: dict | None) -> bool:
        choice = self.store.settings["hdr"]
        if self.hdr_trial or choice == "always":
            return True
        return choice == "apps" and bool(app and app.get("hdr"))

    async def use_hdr(self, on: bool) -> bool:
        """Turn the TV's HDR mode on or off. Only touches it when it has to,
        because most TVs go black for a second."""
        screen = await self.sway.screen()
        if not screen or bool(screen.get("hdr")) == on:
            return bool(screen and screen.get("hdr"))
        if on and not (screen.get("features") or {}).get("hdr"):
            return False
        await self.sway.run(f'output "{screen["name"]}" hdr {"on" if on else "off"}')
        screen = await self.sway.screen()
        return bool(screen and screen.get("hdr"))

    async def restart_screen(self) -> None:
        """Start the window manager again, for example to draw a different way."""
        self.store.save()
        await self.close_app()
        await self.sway.run("exit")

    def set_renderer(self, name: str | None) -> None:
        if name:
            self.renderer_file.write_text(name + "\n")
        else:
            self.renderer_file.unlink(missing_ok=True)

    async def start_hdr_trial(self) -> None:
        """Show HDR for 15 seconds. It only stays if someone says it looks right."""
        self.hdr_trial = True
        if not await self.use_hdr(True):
            await self.end_hdr_trial(keep=False)
            await self.toast("HDR couldn't be turned on. The TV, cable or adapter didn't accept it.")
            return
        await self.read_screen()
        await self.push()

        async def undo():
            await asyncio.sleep(15)
            await self.end_hdr_trial(keep=False)
            await self.toast("HDR is off again.")
        if self.trying:
            self.trying.cancel()
        self.trying = self.spawn(undo())

    async def end_hdr_trial(self, keep: bool) -> None:
        self.hdr_trial, self.trying = False, None
        self.store.data.pop("hdr_pending", None)
        self.set_renderer("vulkan" if keep else None)     # used from the next start
        if not keep:
            self.store.settings["hdr"] = "off"
        self.store.save()
        await self.use_hdr(self.wants_hdr(None))
        await self.read_screen()
        await self.push()

    async def resume_hdr(self) -> None:
        """After the restart that HDR needs: carry on where the person left off."""
        if self.store.data.get("hdr_pending"):
            # Give the home screen time to appear, so the question can be seen.
            for _ in range(40):
                if self.tv_clients:
                    break
                await asyncio.sleep(0.5)
            await asyncio.sleep(3)
            if self.renderer != "vulkan":
                await self.end_hdr_trial(keep=False)
                await self.toast("This graphics chip can't show HDR here, so it stays off.")
                return
            await self.start_hdr_trial()
        elif self.store.settings["hdr"] != "off" and self.renderer != "vulkan":
            self.store.settings["hdr"] = "off"   # nokaze-session fell back, so say so
            self.store.save()

    async def match_video(self) -> None:
        """Switch refresh rate when a video would otherwise play unevenly."""
        setting = self.store.settings["match_refresh"]
        info = self.video
        if setting == "off" or not info.get("playing") or info.get("rate", 1) != 1:
            self.fps_seen = []
            return
        fps = refresh.snap_fps(info.get("fps") or 0)
        if not fps:
            return
        # Changing rate blanks the TV for a second or two, so it has to be worth
        # it. A preview that plays in a corner never is. "When it helps" also
        # leaves adverts and short clips alone and waits until the rate has held
        # for eight seconds: looks happen every two.
        careful = setting != "exact"
        if not info.get("wide", True) or (careful and not info.get("long", True)):
            self.fps_seen = []
            return
        need = 4 if careful else 2
        self.fps_seen = (self.fps_seen + [fps])[-need:]
        if len(self.fps_seen) < need or len(set(self.fps_seen)) != 1:
            return
        screen = await self.sway.screen()
        if not screen or not screen.get("current_mode"):
            return
        mode = refresh.choose_mode(screen["modes"], screen["current_mode"], fps, setting == "exact", self.ceiling())
        if mode:
            log.info("Video is %.3f fps, switching to %.3f Hz", fps, mode["refresh"] / 1000)
            await self.sway.set_mode(screen["name"], mode)
            await self.read_screen()

    async def try_mode(self, mode: dict | None) -> None:
        """Show a new mode for 15 seconds, then go back unless it is kept."""
        before = self.store.settings.get("screen_mode")
        self.store.settings["screen_mode"] = mode
        await self.home_screen_mode()

        async def undo():
            await asyncio.sleep(15)
            self.trying = None
            self.store.settings["screen_mode"] = before
            await self.home_screen_mode()
            await self.push()
            await self.toast("Went back to the previous picture mode.")
        if self.trying:
            self.trying.cancel()
        self.trying = self.spawn(undo())

    # Loops ------------------------------------------------------------------

    async def run_loops(self) -> None:
        await self.home_screen_mode(force=True)
        self.sink = sink.make_sink(self.sway)
        # A paired remote or controller can only come back if Bluetooth is switched on
        self.spawn(system.run("bluetoothctl", "power", "on", timeout=10))
        self.installed = await system.installed_apps() | self.built_in
        self.net = await system.network()
        await self.listen_buttons()
        loops = [self.loop_windows, self.loop_video, self.loop_time, self.loop_slow, self.loop_update, self.loop_steam,
                 self.loop_surround, self.controls.run]
        if self.shell_command:
            loops.append(self.loop_shell)
        for loop in loops:
            self.spawn(self.forever(loop))
        self.spawn(self.resume_hdr())

    async def listen_buttons(self) -> None:
        """Lets nokaze-ctl send button presses, used for the Home key on keyboards."""
        folder = os.environ.get("XDG_RUNTIME_DIR")
        if not folder:
            return
        path = Path(folder) / "nokaze.sock"
        path.unlink(missing_ok=True)
        core = self

        class Listener(asyncio.DatagramProtocol):
            def datagram_received(self, data, _):
                name = data.decode(errors="replace")
                if name in ("up", "down", "left", "right", "ok", "back", "home", "menu", "playpause"):
                    core.spawn(core.action(name))
        await asyncio.get_running_loop().create_datagram_endpoint(
            Listener, local_addr=str(path), family=socket.AF_UNIX)
        path.chmod(0o600)

    async def forever(self, loop) -> None:
        while True:
            try:
                await loop()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s stopped, restarting it", loop.__name__)
            await asyncio.sleep(2)

    async def loop_shell(self) -> None:
        """Keeps the home screen running."""
        self.shell = await asyncio.create_subprocess_exec(*self.shell_command(self.key), start_new_session=True)
        await self.shell.wait()
        log.warning("The home screen closed, opening it again")

    async def loop_windows(self) -> None:
        async for kind, event in self.sway.events("window", "output"):
            if kind == 3:
                await self.on_window(event)
            elif kind == 1:
                await self.on_output()

    async def on_output(self) -> None:
        """A TV was plugged in, or swapped for another one."""
        screen = await self.sway.screen()
        name = screen and (screen["name"], screen.get("make"), screen.get("model"), screen.get("serial"))
        if name != getattr(self, "_screen_name", None):
            self._screen_name = name
            if screen and self.front == HOME:
                await self.home_screen_mode()
                await self.push()

    async def loop_video(self) -> None:
        while True:
            await asyncio.sleep(2)
            run = self.running
            if not run or not run["page"] or self.front != APP:
                continue
            try:
                self.video = await run["page"].video()
                if run["app"]["kind"] == "web" and self.profile and self.profile.get("kid"):
                    target = await run["page"].main()
                    if target and not parental.url_allowed(target["url"], run["app"]["domains"]):
                        await run["page"].go(run["app"]["url"])
                if run["app"].get("tv"):
                    await self.tv_mode(run)
            except APP_ERRORS:
                self.video = {"playing": False}
                continue
            if self.running is run and self.front == APP:
                await self.match_video()

    async def tv_mode(self, run: dict) -> None:
        """Keeps a website app easy to use from the couch. See tvmode.py."""
        page = run["page"]
        target = await page.main()
        if not target:
            return
        await page.evaluate(target, tvmode.OUTLINE)
        if tvmode.open_full_screen(run["app"], target["url"], bool(self.video.get("playing")), run.get("tv_full")):
            run["tv_full"] = target["url"]
            if self.sink and not await page.full_screen():
                await self.sink.key("f")        # the player's own full-screen key

    async def loop_time(self) -> None:
        """Clock, screen time, bedtime and the screensaver."""
        last, minute = time.monotonic(), ""
        unsaved = 0
        while True:
            await asyncio.sleep(1)
            tick = time.monotonic()
            passed, last = min(tick - last, 5), tick
            time.tzset()
            now = datetime.now()
            me = self.profile
            if me and me.get("kid") and self.front == APP:
                unsaved += passed
                if unsaved >= 5:
                    parental.add_usage(self.store.data, me["id"], int(unsaved), now)
                    unsaved -= int(unsaved)
                    self.store.save()
                await self.enforce(me, now)
            await self.check_idle(tick)
            if now.strftime("%H:%M") != minute:
                minute = now.strftime("%H:%M")
                await self.push()

    async def enforce(self, me: dict, now: datetime) -> None:
        reason = parental.blocked_reason(self.store.data, me, None, now)
        if reason:
            await self.close_app()
            await self.push()
            return
        left = parental.remaining_seconds(self.store.data, me, now)
        flag = (me["id"], parental.day(now), self.store.data["bonus"].get(parental.day(now), {}).get(me["id"], 0))
        if left is not None and left <= 300 and flag not in self.warned:
            self.warned.add(flag)
            minutes = max(1, -(-left // 60))
            self.spawn(self.banner(f"{minutes} minute{'s' if minutes > 1 else ''} of screen time left"))

    async def banner(self, text: str) -> None:
        """A strip along the bottom, on top of whatever is playing."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "swaynag", "--edge", "bottom", "--layer", "overlay", "--message", text,
                "--font", "Hanken Grotesk 22", "--background", "000000", "--text", "ffffff",
                "--border-bottom-size", "0", "--message-padding", "24", "--dismiss-button", "",
                "--button-background", "000000", "--button-border-size", "0", "--border", "000000")
        except OSError:
            return
        await asyncio.sleep(8)
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()

    async def check_idle(self, tick: float) -> None:
        s, idle = self.store.settings, tick - self.last_input
        if self.front == APP:
            # Leave games and anything we can't see into alone.
            if not self.running or not self.running["page"] or self.video.get("playing"):
                self.last_input = tick
            elif s["screensaver_minutes"] and idle > s["screensaver_minutes"] * 60:
                await self.go_home()
                self.saver = True
                await self.push()
            return
        if not s["setup_done"]:
            return
        if not self.saver and s["screensaver_minutes"] and idle > s["screensaver_minutes"] * 60:
            self.saver = True
            await self.push()
        if not self.screen_off and s["screen_off_minutes"] and idle > s["screen_off_minutes"] * 60:
            self.screen_off = True
            await self.sway.run("output * power off")

    # Surround sound from separate speakers. See surround.py.

    def surround_plan(self) -> dict:
        return self.store.data.setdefault("surround", {"on": False, "late_ms": None, "fill": "effect", "speakers": []})

    def surround_view(self) -> dict:
        plan, here = self.surround_plan(), {s["sink"] for s in self.surround.present}
        speakers = [{**s, "place": surround.ROLES[s["role"]]["name"], "here": s["sink"] in here} for s in plan["speakers"]]
        fill = plan.get("fill") if plan.get("fill") in surround.FILLS else "effect"
        told = self.surround.late_set
        return {"on": bool(plan["on"]), "late": told if self.surround.active and told is not None else surround.lateness(plan), "speakers": speakers,
                "playing": self.surround.active, "shape": surround.layout_name(surround.layout(plan["speakers"])) if speakers else None,
                "fill": fill, "fills": [[k, v["name"]] for k, v in surround.FILLS.items()], "listening": self.listening,
                "watch": {"on": bool((plan.get("watch") or {}).get("on")), "last": self.watch_last},
                "chime": {"on": bool(plan.get("chime", True)), "ready": bool((plan.get("mic") or {}).get("source")), "last": self.chimed},
                "correct": bool(plan.get("correct", True)), "corrected": sum(1 for s in plan["speakers"] if s.get("eq")),
                "complete": surround.ready(plan["speakers"], {s["sink"] for s in plan["speakers"]}), "measured": plan.get("measured"),
                "mic": {"where": "front" if (plan.get("mic") or {}).get("where") == "front" else "seat",
                        "distance_m": float((plan.get("mic") or {}).get("distance_m") or 2.5)}}

    async def loop_surround(self) -> None:
        """Keeps the sound system matching the speaker plan, as speakers are switched on and off."""
        first = True        # once at the start in any case: an output left over from last time is cleared away
        while True:
            plan = self.surround_plan()
            if first or plan["on"] or self.surround.active or self.surround.loops:
                first = False
                before = (self.surround.active, sorted(s["sink"] for s in self.surround.present))
                await self.surround.keep(plan)
                if before != (self.surround.active, sorted(s["sink"] for s in self.surround.present)):
                    await self.push()
                try:
                    await self.watch_timing(plan)
                except Exception:                    # a failed check must never stop the sound being kept up
                    log.exception("Checking the speakers' timing failed.")
            self.call_speakers(plan)
            try:
                await self.chime_returned(plan)
            except Exception:                        # never in the way of keeping the sound up
                log.exception("Timing a speaker that came back failed.")
            await asyncio.sleep(3)

    CHIME_AFTER = 6.0           # seconds a speaker has been back before it is timed: its connection settles first

    async def chime_returned(self, plan: dict) -> None:
        """A Bluetooth speaker that comes back plays late by a new amount. It and a speaker that stayed play a short
        chime, and the microphone of the last measurement sets the one that came back right again."""
        placed = {s["sink"]: s for s in plan["speakers"]}
        here = {s["sink"] for s in self.surround.present}
        wireless = {k for k in placed if surround.bluetooth_address(k)}
        now = time.monotonic()
        for sink in (here - self.present_before) & wireless:
            self.returned[sink] = now
        self.present_before = here
        for sink in [k for k in self.returned if k not in here or k not in placed]:
            del self.returned[sink]                 # gone again, or no longer part of the set
        source = (plan.get("mic") or {}).get("source")
        if not self.returned or not plan["on"] or not plan.get("chime", True) or not source or not self.surround.active:
            if not (plan["on"] and plan.get("chime", True) and source):
                self.returned.clear()               # nothing to time them with: don't chime much later out of the blue
            return
        if now - max(self.returned.values()) < self.CHIME_AFTER or self.listening or (self.surround.player and not self.surround.player.done()):
            return
        if not any(m["source"] == source for m in self.surround.mics):
            self.returned.clear()                   # the microphone is not plugged in: nothing to be done
            return
        port = await self.surround.mic_port(str(source))
        back = [s["sink"] for s in plan["speakers"] if s["sink"] in self.returned and s["sink"] in here]
        self.returned.clear()
        if not port or len(placed.keys() & here) < 2:
            return
        front = lambda k: placed[k]["role"] in ("front", "front_left", "front_right")
        others = sorted((k for k in placed.keys() & here if k not in back), key=lambda k: (not front(k), k))
        stayed = others[0] if others else sorted(back, key=lambda k: (not front(k), k))[0]      # all came back: the front one is what the rest go by
        told = []
        for sink in [k for k in back if k != stayed]:
            got = None
            for _ in range(2):                      # once more if someone talked over it
                got = await self.surround.time_against(port, plan["speakers"], sink, stayed)
                if got:
                    break
                await asyncio.sleep(1.0)
            label = placed[sink].get("label") or sink
            if not got:
                told.append({"label": label, "by_ms": None})
                continue
            heard = surround.at_seat({sink: got[0], stayed: got[1]}, plan["speakers"], plan.get("mic"))
            move = heard[stayed] - heard[sink]
            if abs(move) > CLOSE_ENOUGH_MS:
                plan["speakers"], plan["late_ms"], move = surround.rejoin(plan["speakers"], plan.get("late_ms"), sink, heard[sink], heard[stayed])
                await self.surround_changed()
            else:
                move = 0
            told.append({"label": label, "by_ms": move})
            log.info("%s came back and was heard %d ms off %s: moved by %d ms", label, heard[stayed] - heard[sink], placed[stayed].get("label") or stayed, move)
        if told:
            self.chimed = {"at": datetime.now().strftime("%H:%M"), "against": placed[stayed].get("label") or stayed, "speakers": told}
            await self.push()

    def call_speakers(self, plan: dict) -> None:
        """Bluetooth speakers that have a place but aren't connected are called, again and again, so they join by
        themselves once they are switched on. First every 20 seconds, then less often, every two minutes at most."""
        if not plan.get("on"):
            self.calling.clear()
            return
        here, now = {s["sink"] for s in self.surround.present}, time.monotonic()
        for s in plan["speakers"]:
            address = surround.bluetooth_address(s["sink"])
            if not address or s["sink"] in here:
                self.calling.pop(s["sink"], None)
                continue
            due, wait = self.calling.get(s["sink"], (now, 20.0))
            if now >= due:
                self.calling[s["sink"]] = (now + wait, min(120.0, wait * 1.5))
                asyncio.ensure_future(system.run("bluetoothctl", "connect", address, timeout=25))

    LOOK_EVERY = 30             # seconds between two looks at the room while something plays

    def watch_says(self, found: str, **more) -> None:
        self.watch_last = {"at": datetime.now().strftime("%H:%M"), "found": found, **more}

    async def watch_timing(self, plan: dict) -> None:
        """"Keep in time while playing": with a microphone left plugged in, listens to the room while a show or music
        plays, works out from that sound whether the rear speakers are still in time with the front, and moves one that
        has drifted. It plays nothing itself. See live.py for how, and for what it can't tell."""
        watch = plan.get("watch") or {}
        if not watch.get("on") or not self.surround.active:
            self.watch_next = None
            return
        now = time.monotonic()
        if self.watch_next is None:
            self.watch_next = now + 10
        if now < self.watch_next or self.listening or self.surround.testing:
            return
        self.watch_next = now + self.LOOK_EVERY
        before = self.watch_last
        here = {s["sink"] for s in self.surround.present}
        by_role = {s["role"]: s for s in plan["speakers"] if s["sink"] in here}
        rears = [r for r in ("rear_left", "rear_right") if r in by_role]
        if (plan.get("fill") or "effect") != "effect":
            self.watch_says("needs_effect")
        elif "front" not in by_role or not rears:
            self.watch_says("needs_shape")
        else:
            dump = await self.surround.look()
            port = await self.surround.mic_port(str(watch.get("source"))) if any(m["source"] == watch.get("source") for m in self.surround.mics) else None
            if not port:
                self.watch_says("no_mic")
            elif not surround.playing(dump):
                return                                   # nothing is playing: there is nothing to listen to
            else:
                key = tuple(sorted((s["sink"], s["role"]) for s in plan["speakers"]))
                if not self.keeper or self.keeper[0] != key:         # other speakers or places: what was learned no longer holds
                    self.keeper = (key, live.Keeper())
                keeper = self.keeper[1]
                heard = await self.surround.listen(port)
                if heard is None:
                    self.watch_says("cant")
                else:
                    fill = surround.FILLS["effect"]["delay"] * 1000
                    found = await asyncio.to_thread(live.measure, *heard, fill, live.RATE, keeper.avoid)
                    label = {role: s.get("label") or s["sink"] for role, s in by_role.items()}
                    moves = keeper.step({k: v for k, v in found.items() if k == "front" or k in rears}, 2 * surround.seat_ms(plan.get("mic")))
                    for role, by in moves:
                        plan["speakers"] = surround.shift(plan["speakers"], by_role[role]["sink"], by)
                    if moves:
                        self.store.save()
                        await self.surround.keep(plan)
                    said = dict(keeper.said)
                    entry = {"at": datetime.now().strftime("%H:%M:%S"), "front": round(found.get("front", 0)),
                             "moves": [[label.get(role, role), by] for role, by in moves]}
                    for role in rears:
                        entry[role] = [round(found[role][0], 1), round(found[role][1])] if role in found else None
                    self.watch_log = (self.watch_log + [entry])[-12:]
                    log.info("Keeping in time: %s", entry)
                    if "front" not in found:
                        self.watch_says("unclear")
                    elif said:
                        self.watch_says(said["found"], label=label.get(said.get("name"), ""), ms=said.get("ms", 0))
                    else:
                        self.watch_says("listening")
        if self.watch_last != before:
            await self.push()

    async def op_surround_watch_log(self, a):
        """The last looks at the room, newest first, for seeing what "Keep in time while playing" made of them."""
        self.need_admin()
        plan = self.surround_plan()
        names = {s["role"]: s.get("label") or s["sink"] for s in plan["speakers"]}
        return {"looks": list(reversed(self.watch_log)), "names": names, "target": round(2 * surround.seat_ms(plan.get("mic")), 1)}

    async def op_surround_mic_place(self, a):
        """Where the microphone stands: at the seat, or by the TV with the seat so many metres away."""
        self.need_admin()
        where = "front" if a.get("where") == "front" else "seat"
        self.surround_plan()["mic"] = {"where": where, "distance_m": round(max(0.5, min(12.0, float(a.get("distance_m") or 2.5))), 1)}
        self.store.save()
        await self.push()

    async def op_surround_watch(self, a):
        """Switches "Keep the timing checked" on, with the microphone to use, or off."""
        self.need_admin()
        plan = self.surround_plan()
        if not a.get("on"):
            plan["watch"] = {"on": False}
            self.watch_last = None
        else:
            await self.surround.look()
            mics = self.surround.mics
            mic = next((m for m in mics if m["source"] == a.get("source")), mics[0] if len(mics) == 1 and not a.get("source") else None)
            if not mic:
                raise Refused("Plug a microphone into the box first, and leave it plugged in." if not mics else "Choose the microphone.")
            plan["watch"] = {"on": True, "source": mic["source"]}
            self.watch_next = None
        self.store.save()
        await self.push()

    async def surround_changed(self) -> None:
        self.store.save()
        await self.surround.keep(self.surround_plan())

    async def op_surround_outputs(self, a):
        """Every sound output there is now, for choosing speakers."""
        self.need_admin()
        await self.surround.look()
        mine = {s["sink"]: s for s in self.surround_plan()["speakers"]}
        return [{"sink": s["sink"], "label": s["label"], "bluetooth": s["bluetooth"], "role": mine.get(s["sink"], {}).get("role")}
                for s in self.surround.present]

    async def op_surround_place(self, a):
        """Gives one speaker a place in the room, or takes it out with role None."""
        self.need_admin()
        plan, sink, role = self.surround_plan(), str(a["sink"]), a.get("role")
        rest = [s for s in plan["speakers"] if s["sink"] != sink]
        old = next((s for s in plan["speakers"] if s["sink"] == sink), None)
        if role is None:
            new = rest
        else:
            if role not in surround.ROLES:
                raise Refused("That isn't a place.")
            await self.surround.look()
            label = next((s["label"] for s in self.surround.present if s["sink"] == sink), (old or {}).get("label") or sink)
            clash = set(surround.ROLES[role]["take"])
            rest = [s for s in rest if not clash & set(surround.ROLES[s["role"]]["take"])]     # the new one takes the place over
            if role == "sub":
                rest = [{k: v for k, v in s.items() if k != "sub"} for s in rest]            # a subwoofer of its own replaces a wired one
            two = len(surround.ROLES[role]["take"]) == 2
            # pair: a stereo set of two speakers that connects as one, so it stands at the left and the right, not in the middle
            new = rest + [{"sink": sink, "label": label, "role": role, "delay_ms": (old or {}).get("delay_ms", 0),
                           "volume": (old or {}).get("volume", 1.0), "pair": two and bool(a.get("pair")),
                           "swap": two and bool((old or {}).get("swap")), "sub": role != "sub" and bool((old or {}).get("sub"))}]
        plan["speakers"] = surround.shift(new, "", 0)
        plan.pop("measured", None)              # other speakers or places: it has to be measured again
        if not new:
            plan["on"] = False
        await self.surround_changed()

    async def op_surround_sub_through(self, a):
        """For a subwoofer that is plugged into another speaker: the subwoofer's channel is sent to that speaker.
        With sink None, there is no such subwoofer."""
        self.need_admin()
        plan, through = self.surround_plan(), a.get("sink")
        if through is not None and not any(s["sink"] == through and s["role"] != "sub" for s in plan["speakers"]):
            raise Refused("Give that speaker its place first.")
        plan["speakers"] = [dict(s, sub=s["sink"] == through) for s in plan["speakers"] if through is None or s["role"] != "sub"]
        await self.surround_changed()

    async def op_surround_swap(self, a):
        """Swaps the left and right of a speaker that plays both sides, for a pair set up the other way round."""
        self.need_admin()
        for s in self.surround_plan()["speakers"]:
            if s["sink"] == a.get("sink") and len(surround.ROLES[s["role"]]["take"]) == 2:
                s["swap"] = not s.get("swap")
                return await self.surround_changed()
        raise Refused("That speaker plays one side only.")

    async def op_surround_switch(self, a):
        self.need_admin()
        plan = self.surround_plan()
        if a.get("on"):
            try:
                surround.check(plan["speakers"])
            except surround.Problem as e:
                raise Refused(str(e)) from e
            if not plan["speakers"]:
                raise Refused("Choose the speakers first.")
        plan["on"] = bool(a.get("on"))
        await self.surround_changed()
        if plan["on"] and not self.surround.active:
            raise Refused("It is on, but a front speaker isn't connected, so sound stays on the TV for now.")

    async def op_surround_sound(self, a):
        """A test sound: 'find' on one speaker directly, 'timing' as clicks on a speaker and the one it is matched to,
        'level' as noise on one speaker, 'all' as clicks everywhere, 'stop'."""
        self.need_admin()
        what, sink, plan = a.get("what"), a.get("sink"), self.surround_plan()
        if what == "stop":
            await self.surround.stop_sound()
            return await self.surround.keep(plan)
        if what == "find":       # straight to the speaker. With a side, only that speaker of a stereo pair plays.
            swap = any(s["sink"] == sink and s.get("swap") for s in plan["speakers"])
            side = {"left": ["FR" if swap else "FL"], "right": ["FL" if swap else "FR"]}.get(a.get("side"), ["FL", "FR"])
            return await self.surround.sound("rumble" if a.get("low") else "chime", ["FL", "FR"], side, target=str(sink))
        if not self.surround.active:
            raise Refused("Switch surround sound on first.")
        channels = surround.layout(plan["speakers"])
        own = next((surround.ROLES[s["role"]]["take"] for s in plan["speakers"] if s["sink"] == sink), None)
        if what == "all":
            return await self.surround.sound("click", channels, channels)
        if own is None:
            raise Refused("That speaker isn't part of the set.")
        if what == "level":
            return await self.surround.sound("hiss", channels, own)
        match = next((surround.ROLES[s["role"]]["take"] for s in plan["speakers"] if s["sink"] == a.get("against")), [])
        await self.surround.sound("click", channels, own + match)

    async def op_surround_shift(self, a):
        """Moves one speaker later or earlier by some milliseconds."""
        self.need_admin()
        plan = self.surround_plan()
        plan["speakers"] = surround.shift(plan["speakers"], str(a["sink"]), max(-100, min(100, int(a["ms"]))))
        await self.surround_changed()

    async def op_surround_volume(self, a):
        """How loud one speaker is against the others. Works while a test sound plays, and before surround is switched on."""
        self.need_admin()
        for s in self.surround_plan()["speakers"]:
            if s["sink"] == a["sink"]:
                s["volume"] = round(max(0.1, min(1.0, float(a["volume"]))), 2)
                self.store.save()
                return await self.surround.set_volume(s["sink"], s["volume"])
        raise Refused("That speaker isn't part of the set.")

    async def op_surround_late(self, a):
        """Moves how late the sound is said to be against the picture. Players that ask are told, and hold the picture back."""
        self.need_admin()
        plan = self.surround_plan()
        front = surround.lateness({**plan, "late_ms": 0})           # what the front speakers are held back by
        now = self.surround.late_set if self.surround.active and self.surround.late_set is not None else surround.lateness(plan)
        plan["late_ms"] = max(0, min(500, now + max(-100, min(100, int(a["by"]))) - front))
        await self.surround_changed()

    async def op_surround_fill(self, a):
        """What speakers other than the front ones do with ordinary stereo sound."""
        self.need_admin()
        if a.get("mode") not in surround.FILLS:
            raise Refused("That isn't one of the choices.")
        self.surround_plan()["fill"] = a["mode"]
        await self.surround_changed()

    async def op_surround_mics(self, a):
        self.need_admin()
        await self.surround.look()
        return [{"source": m["source"], "label": m["label"]} for m in self.surround.mics]

    async def op_surround_measure(self, a):
        """Sets the timing with a microphone: each speaker plays bursts of noise, the microphone listens."""
        self.need_admin()
        plan = self.surround_plan()
        if self.listening:
            raise Refused("It is listening already.")
        await self.surround.look()
        if not any(m["source"] == a.get("source") for m in self.surround.mics):
            raise Refused("That microphone isn't plugged in.")
        port = await self.surround.mic_port(str(a["source"]))
        if not port:
            raise Refused("That microphone gives no sound.")

        plan.setdefault("mic", {})["source"] = str(a["source"])       # the microphone a speaker that comes back is timed with later
        passes = [1]

        async def tell(step):
            self.listening = {**step, "pass": passes[0]}
            await self.push()

        before = {s["sink"]: int(s.get("delay_ms", 0)) for s in plan["speakers"]}
        self.listening = {"label": "", "n": 0, "of": len(plan["speakers"]), "pass": 1}
        try:
            got = await self.surround.calibrate(plan, port, tell)
        except surround.Problem as e:
            self.listening = None
            raise Refused(str(e)) from e
        speakers, quiet = got["speakers"], []
        at_seat = (plan.get("mic") or {}).get("where") != "front"       # by the TV the front sounds louder than it is at the seat
        noisy = set(got.get("noisy") or ())
        # Loudness and room correction are made for the seat, so they are only set from a measurement at the seat: bass
        # and tone differ from spot to spot in a room, and by the TV the microphone would hear another room than you do.
        if got["curves"] and at_seat:           # a speaker that was only ever heard through other noise keeps what it had
            clean = {k: v for k, v in got["curves"].items() if k not in noisy}
            speakers, quiet = tone.tune(speakers, clean, {k: v for k, v in got["levels"].items() if k in clean},
                                        set_loudness=at_seat and not noisy, unsure=got.get("unsure"))
        plan["speakers"] = speakers
        if got["late_ms"] is not None:
            plan["late_ms"] = got["late_ms"]
        plan["measured"] = {"at": datetime.now().strftime("%d %b, %H:%M"), "heard": len(got["heard"]), "of": len(plan["speakers"])}
        await self.surround_changed()
        slowest = max(got["heard"].values())
        # Then it checks its own work: every speaker once more, now with its delay in place. What is still off is
        # put right and checked again. A few ms is as close as Bluetooth speakers stay, so that much is left alone.
        left_over = None
        try:
            while len(got["heard"]) >= 2 and passes[0] < MEASURE_PASSES:
                passes[0] += 1
                self.listening = {"label": "", "n": 0, "of": len(plan["speakers"]), "pass": passes[0]}
                await self.push()
                await asyncio.sleep(1.0)
                try:
                    check = await self.surround.calibrate(plan, port, tell, timing_only=True)
                except surround.Problem:
                    break                               # nothing heard this time: what the first pass set stays
                now = {s["sink"]: int(s.get("delay_ms", 0)) for s in plan["speakers"]}
                moves = {s["sink"]: int(s.get("delay_ms", 0)) - now[s["sink"]] for s in check["speakers"] if s["sink"] in check["heard"]}
                left_over = max(moves.values(), default=0) - min(moves.values(), default=0) if len(moves) >= 2 else None
                log.info("Measuring, pass %d: still off by %s ms (%s)", passes[0], left_over, moves)
                if left_over is None or left_over <= CLOSE_ENOUGH_MS:
                    break
                for s in plan["speakers"]:              # only the delays: loudness and room correction stay as the first pass set them
                    s["delay_ms"] = next((int(c.get("delay_ms", 0)) for c in check["speakers"] if c["sink"] == s["sink"]), s["delay_ms"])
                if check["late_ms"] is not None:
                    plan["late_ms"] = check["late_ms"]
                await self.surround_changed()
                if passes[0] == MEASURE_PASSES:
                    left_over = None                    # put right once more, but not checked after that
        finally:
            self.listening = None

        def biggest(s):
            """The strongest thing room correction does to a speaker, for telling the owner."""
            eq = s.get("eq") or []
            return max(eq, key=lambda f: abs(f[2])) if s["sink"] in got["curves"] and eq else None
        return {"late": surround.lateness(plan), "loudness_set": at_seat and bool(got["levels"]) and not noisy, "noise": bool(noisy),
                "passes": passes[0], "left_over_ms": left_over, "at_seat": at_seat, "speakers": [
            {"label": s.get("label") or s["sink"], "heard": s["sink"] in got["heard"], "delay_ms": s["delay_ms"],
             "was_off_ms": slowest - got["heard"][s["sink"]] if s["sink"] in got["heard"] else None,
             "changed_ms": int(s["delay_ms"]) - before[s["sink"]], "volume": s.get("volume", 1.0), "too_quiet": s["sink"] in quiet,
             "sounded": s["sink"] in got["curves"], "noisy": s["sink"] in noisy,
             "by_tone": s["sink"] in got.get("by_tone", []), "unclear": s["sink"] in got.get("unclear", []),
             "filters": len(s.get("eq") or []) if at_seat and s["sink"] in got["curves"] and s["sink"] not in noisy else None,
             "biggest": biggest(s)} for s in plan["speakers"]]}

    async def op_surround_chime(self, a):
        """Whether a Bluetooth speaker that comes back is timed again with a short chime."""
        self.need_admin()
        self.surround_plan()["chime"] = bool(a.get("on"))
        self.store.save()

    async def op_surround_correct(self, a):
        """Room correction on or off. What was measured is kept either way."""
        self.need_admin()
        self.surround_plan()["correct"] = bool(a.get("on"))
        await self.surround_changed()

    # Sound character: how the set sounds, to each profile's own taste. See surround.py.

    def sound_view(self) -> dict:
        mine = (self.profile or {}).get("sound") or {}
        chosen = mine.get("character") if mine.get("character") in surround.CHARACTERS or mine.get("character") == "custom" else "natural"
        player = self.surround.player
        return {"character": chosen, "name": "Custom" if chosen == "custom" else surround.CHARACTERS[chosen][0],
                "custom": surround.clean_tone(mine.get("custom") or []) if "custom" in mine else None,
                "tone": list(surround.character({**mine, "character": chosen})), "most": surround.MOST_TONE,
                "characters": [[k, v[0], v[1], list(v[2])] for k, v in surround.CHARACTERS.items()],
                "sample": bool(self.surround.sampling and player and not player.done())}

    async def apply_sound(self) -> None:
        """Whoever is watching now hears their own sound character."""
        self.surround.tone = surround.character((self.profile or {}).get("sound"))
        if self.surround.active:
            await self.surround.keep(self.surround_plan())

    async def op_sound_character(self, a):
        """One of the ready-made characters, or the profile's own: {"character": ..} or {"custom": [bass, voices, treble]}."""
        me = self.profile
        if not me:
            raise Refused("Choose a profile first.")
        mine = dict(me.get("sound") or {})
        if "custom" in a:
            mine["character"], mine["custom"] = "custom", surround.clean_tone(a["custom"])
        elif a.get("character") == "custom":
            mine.setdefault("custom", list(surround.character(mine)))      # the first time, it starts from what was chosen
            mine["character"] = "custom"
        elif a.get("character") in surround.CHARACTERS:
            mine["character"] = a["character"]
        else:
            raise Refused("That sound character doesn't exist.")
        me["sound"] = mine
        self.store.save()
        await self.apply_sound()

    async def op_sound_sample(self, a):
        """A short piece of music for hearing a sound character, on or off."""
        if not a.get("on"):
            return await self.surround.stop_sound()
        if not self.surround.active:
            raise Refused("Turn surround sound on first. The sound character is part of it.")
        await self.surround.demo()

    async def op_find_speakers(self, a):
        self.need_admin()
        return await system.bluetooth_find(speakers=True)

    async def op_pair_speaker(self, a):
        self.need_admin()
        if not await system.bluetooth_pair(str(a["mac"])):
            raise Refused("It didn't pair. Put the speaker in pairing mode, keep it close, then try again.")
        await system.run("bluetoothctl", "trust", str(a["mac"]), timeout=8)       # so it may come back by itself later

    async def loop_slow(self) -> None:
        """Every 15 seconds: network. Every few hours: artwork and update status."""
        rounds = 0
        while True:
            before = json.dumps(self.net)
            self.net = await system.network()
            if json.dumps(self.net) != before:
                await self.push()
            if rounds in (2, 8, 40):        # the sound system needs a moment after starting
                await self.full_volume()
            if self.net["online"] and CHROME not in self.installed and rounds % 20 == 0:
                self.install(CHROME, "The web player")
            if rounds % 960 == 0 or (self.net["online"] and '"online": false' in before):
                self.os = await system.os_status()
                if self.net["online"]:
                    self.spawn(self.new_art())
                    self.spawn(self.new_icons())
                await self.push()
            rounds += 1
            await asyncio.sleep(15)

    async def new_art(self, force: bool = False) -> int:
        added = await self.art.refresh(force)
        if added:
            await self.push()
        return added

    async def new_icons(self, everything: bool = False) -> None:
        wanted = self.apps() if everything else [a for a in self.apps() if self.is_added(a)]
        if await self.icons.update(wanted, self.push):
            await self.push()

    async def mark_healthy(self) -> None:
        """This version starts properly, so the automatic roll back can stand down."""
        then = self.store.data.pop("after_update", None)
        if then:
            self.store.save()
            if time.time() - then["at"] < 3600:         # nobody asked for the light to come on
                self.screen_off = True
                await self.sway.run("output * power off")
            else:
                then = None
        await asyncio.sleep(20)
        if self.tv_clients:
            await system.helper("healthy")
            if then and then["sleep"] and self.screen_off:     # still off: no button was pressed
                await system.run("systemctl", "suspend")
                self.last_input = time.monotonic()

    async def full_volume(self) -> None:
        """Once: turn the PC's own volume all the way up. Linux starts a new sound
        output at 40%, which is very quiet on a TV. The TV sets the loudness."""
        if self.store.data.get("volume_set"):
            return
        code, _ = await system.run("wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "1.0", timeout=5)
        if code == 0:
            await system.run("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0", timeout=5)
            self.store.data["volume_set"] = True
            self.store.save()

    async def loop_steam(self) -> None:
        """Steam stays in Big Picture. If its desktop window shows up, switch it back."""
        asked = 0.0
        while True:
            await asyncio.sleep(4)
            now, on = time.monotonic(), self.running
            if not on or on["app"].get("flatpak") != "com.valvesoftware.Steam" or now - on["started"] < 30:
                continue
            titles = {w["title"] for w in await self.app_windows()}
            if "Steam" in titles and "Steam Big Picture Mode" not in titles and now - asked > 20:
                asked = now
                log.info("Steam left Big Picture. Switching it back.")
                await system.run(*self.native_command(on["app"]), "steam://open/bigpicture", timeout=15)

    # Updates ----------------------------------------------------------------

    async def loop_update(self) -> None:
        """Finish a downloaded update at night, when nobody is using the TV."""
        while True:
            await asyncio.sleep(300)
            if self.store.settings["auto_update"] and not await self.not_now():
                self.os = await system.os_status()
                if self.os.get("waiting") and not await self.not_now():
                    await self.finish_update(sleep=False)

    async def not_now(self) -> str | None:
        code, out = await system.run("systemctl", "--user", "is-active", "nokaze-apps-update.service", timeout=8)
        installing = bool(self.jobs or self.opening) or out in ("active", "activating")
        return updates.why_wait(datetime.now(), time.monotonic() - self.last_input,
                                self.running["app"] if self.running else None,
                                bool(self.video.get("playing")), installing, updates.sound_playing())

    async def finish_update(self, sleep: bool) -> None:
        log.info("Restarting to finish an update")
        await self.close_app()
        self.store.data["after_update"] = {"at": time.time(), "sleep": sleep}
        self.store.save()
        await system.run("systemctl", "reboot")

    # Requests from the TV screen --------------------------------------------

    async def request(self, op: str, a: dict):
        handler = getattr(self, "op_" + op, None) if re.fullmatch(r"[a-z_]+", op) else None
        if not handler:
            raise Refused("Unknown request.")
        result = await handler(a)
        await self.push()
        return result

    async def op_state(self, a):
        return None

    async def op_touch(self, a):
        await self.touch()

    async def op_launch(self, a):
        return await self.launch(a["app"])

    async def op_close(self, a):
        await self.close_app()

    async def op_remove_app(self, a):
        self.need_admin()
        app = self.app(a["app"])
        if self.running and self.running["app"]["id"] == app["id"]:
            await self.close_app()
        if app["kind"] != "web" and app["flatpak"] in self.installed:
            if not await system.remove_app(app["flatpak"]):
                raise Refused(f"{app['name']} couldn't be uninstalled. Try again.")
            self.installed = await system.installed_apps() | self.built_in
        if app.get("custom"):
            self.icons.forget(app["id"])
            self.store.data["custom_apps"] = [c for c in self.store.data["custom_apps"] if c["id"] != app["id"]]
        self.store.data["added"] = [i for i in self.store.data["added"] if i != app["id"]]
        self.store.save()

    async def op_add_app(self, a):
        """Install from the app store."""
        self.need_admin()
        app = self.app(a["app"])
        if self.is_added(app):
            return
        package = self.package(app)
        if package not in self.installed and not self.net.get("online"):
            raise Refused(f"Connect to the internet to install {app['name']}.")
        if app["kind"] == "web":
            self.store.data["added"].append(app["id"])
            self.store.save()
            await self.toast(f"{app['name']} is on your home screen.")
        if package not in self.installed:
            self.install(package, app["name"] if app["kind"] != "web" else "The web player")

    async def op_open_store(self, a):
        """The store opened, so make sure every logo is there."""
        if self.net.get("online"):
            self.spawn(self.new_icons(everything=True))

    async def op_search_store(self, a):
        """Search Flathub, the main catalog of Linux apps."""
        self.need_admin()
        text = str(a["q"]).strip()[:60]
        if not text:
            return []
        try:
            hits = await system.search_flathub(text)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError) as e:
            log.info("Store search failed: %r", e)
            raise Refused("The search didn't work. Check the internet connection and try again.") from e
        ours = {x["flatpak"]: x["id"] for x in self.apps() if x.get("flatpak")}
        self.found = {h["flatpak"]: h for h in hits}
        return [{**{k: h[k] for k in ("flatpak", "name", "about", "verified", "game")}, "id": ours.get(h["flatpak"])} for h in hits]

    async def op_add_found(self, a):
        """Install something from the search results."""
        self.need_admin()
        hit = self.found.get(a["flatpak"])
        if not hit:
            raise Refused("Search again, then pick the app.")
        known = next((x for x in self.apps() if x.get("flatpak") == hit["flatpak"]), None)
        if not known:
            known = {"id": "app-" + secrets.token_hex(4), "name": hit["name"], "kind": "game" if hit["game"] else "native",
                     "flatpak": hit["flatpak"], "args": [], "about": hit["about"], "custom": True}
            self.store.data["custom_apps"].append(known)
            self.store.save()
            self.spawn(self.new_icons())
        await self.op_add_app({"app": known["id"]})
        return {"id": known["id"]}

    async def op_add_site(self, a):
        self.need_admin()
        text = str(a["url"]).strip()
        url = text if "://" in text else "https://" + text
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").lower()
        except ValueError:
            host = ""
        if not host or "." not in host or parts.scheme != "https" or " " in url or parts.username:
            raise Refused("That doesn't look like a website. Try something like twitch.tv.")
        domain = host.removeprefix("www.")
        name = str(a.get("name") or domain.split(".")[-2].capitalize()).strip()[:24]
        app = {"id": "site-" + secrets.token_hex(4), "name": name, "kind": "web", "url": url,
               "domains": [domain], "about": domain, "custom": True}
        self.store.data["custom_apps"].append(app)
        self.store.save()
        self.spawn(self.new_icons())
        return {"id": app["id"], "name": name}

    async def op_app_hz(self, a):
        self.app(a["app"])
        table = self.store.data.setdefault("app_hz", {})
        if a["hz"] in (24, 25, 50, 60):
            table[a["app"]] = a["hz"]
        else:
            table.pop(a["app"], None)
        self.store.save()

    # Profiles and parental controls

    async def op_choose_profile(self, a):
        target = self.store.profile(a["id"])
        if not target:
            raise Refused("That profile no longer exists.")
        kids = any(p.get("kid") for p in self.store.data["profiles"])
        coming_from_adult = self.profile and not self.profile.get("kid")
        if not target.get("kid") and kids and not coming_from_adult:
            self.verify_pin(a.get("pin"))
        if target["id"] != self.profile_id:
            await self.close_app()
        self.profile_id = target["id"]
        await self.apply_sound()

    async def op_leave_profile(self, a):
        await self.close_app()
        self.profile_id = None
        await self.surround.stop_sound()
        await self.apply_sound()

    def clean_profile(self, a: dict, old: dict) -> dict:
        p = dict(old)
        if "name" in a:
            p["name"] = "".join(c for c in str(a["name"]) if c.isprintable()).strip()[:20]
            if not p["name"]:
                raise Refused("Enter a name.")
        if "kid" in a:
            p["kid"] = bool(a["kid"])
        if "allowed_apps" in a:
            known = {x["id"] for x in self.apps()}
            p["allowed_apps"] = [x for x in a["allowed_apps"] if x in known]
        if "daily_minutes" in a:
            m = a["daily_minutes"]
            p["daily_minutes"] = max(15, min(720, int(m))) if m else None
        if "bedtime" in a:
            b = a["bedtime"]
            if b:
                parental._minutes(b["start"]), parental._minutes(b["end"])
                b = {"start": b["start"], "end": b["end"]}
            p["bedtime"] = b or None
        return p

    async def op_save_profile(self, a):
        self.need_admin()
        people = self.store.data["profiles"]
        old = self.store.profile(a.get("id"))
        if a.get("id") and not old:
            raise Refused("That profile no longer exists.")
        if not old and len(people) >= 6:
            raise Refused("Six profiles is the most Nokaze TV can hold.")
        base = old or {"id": secrets.token_hex(4), "name": "", "kid": False, "allowed_apps": [],
                       "color": COLORS[len(people) % len(COLORS)], "daily_minutes": None, "bedtime": None}
        if a.get("kid") and not base["kid"]:
            if not self.store.data["pin"]:
                raise Refused("Set a parent PIN before making a kids' profile.")
            if not a.get("allowed_apps"):
                a = {**a, "allowed_apps": [x["id"] for x in self.apps() if x.get("kid_default")]}
        new = self.clean_profile(a, base)
        others = [p for p in people if p["id"] != new["id"]]
        if new["kid"] and not any(not p.get("kid") for p in others):
            raise Refused("Keep at least one parent's profile.")
        if not new["name"]:
            raise Refused("Enter a name.")
        self.store.data["profiles"] = [new if p["id"] == new["id"] else p for p in people] + ([] if old else [new])
        self.store.save()
        if len(self.store.data["profiles"]) == 1:
            self.profile_id = new["id"]
        return {"id": new["id"]}

    async def op_delete_profile(self, a):
        self.need_admin()
        if a["id"] == self.profile_id:
            raise Refused("Switch to another profile before deleting this one.")
        target = self.store.profile(a["id"])
        if not target:
            return
        self.store.data["profiles"] = [p for p in self.store.data["profiles"] if p["id"] != a["id"]]
        self.store.save()
        folder = self.web_data / target["id"]
        if folder.is_dir() and re.fullmatch(r"[0-9a-f]{8}", target["id"]):
            await system.run("rm", "-rf", "--", str(folder), timeout=60)

    async def op_set_pin(self, a):
        self.need_admin()
        if self.store.data["pin"]:
            self.verify_pin(a.get("old"))
        new = str(a.get("pin") or "")
        if not new:
            if any(p.get("kid") for p in self.store.data["profiles"]):
                raise Refused("Delete the kids' profiles before removing the PIN.")
            self.store.data["pin"] = None
        elif re.fullmatch(r"\d{4}", new):
            self.store.data["pin"] = await asyncio.to_thread(hash_secret, new)
        else:
            raise Refused("Use four digits.")
        self.store.save()

    async def op_more_time(self, a):
        self.verify_pin(a.get("pin"))
        me = self.profile
        if not me or not me.get("kid"):
            return
        now, minutes = datetime.now(), max(5, min(180, int(a["minutes"])))
        if parental.in_bedtime(me.get("bedtime"), now):
            raise Refused("It's past bedtime. Change bedtime from a parent's profile.")
        parental.add_bonus(self.store.data, me["id"], minutes * 60, now)
        self.store.save()

    # Settings

    # Yuki: off until a parent enters her address and agrees that the safety code matches.

    async def op_yuki_look(self, a):
        self.need_admin()
        try:
            found = await yuki.look(yuki.address(a.get("address", "")))
        except (ValueError, yuki.Unreachable) as e:
            raise Refused(str(e)) from e
        return {"url": found["url"], "code": found["code"], "at_home": yuki.at_home(found["url"])}

    async def op_yuki_save(self, a):
        self.need_admin()
        try:
            found = await yuki.look(yuki.address(a.get("address", "")))
        except (ValueError, yuki.Unreachable) as e:
            raise Refused(str(e)) from e
        if found["code"] != a.get("code"):      # the server changed between looking and agreeing
            raise Refused("The safety code changed. Check the address and try again.")
        self.store.data["assistant"] = {"on": True, **found}
        self.store.save()

    async def op_yuki_switch(self, a):
        self.need_admin()
        saved = self.store.data.get("assistant")
        if not saved:
            raise Refused("Set Yuki up first.")
        saved["on"] = bool(a.get("on"))
        self.store.save()
        if not saved["on"] and self.running and self.running["app"].get("assistant"):
            await self.close_app()

    async def op_yuki_forget(self, a):
        self.need_admin()
        if self.running and self.running["app"].get("assistant"):
            await self.close_app()
        self.store.data["assistant"] = None
        self.store.save()

    async def op_setting(self, a):
        self.need_admin()
        allowed = {
            "match_refresh": lambda v: v in ("off", "auto", "exact"), "vrr": lambda v: isinstance(v, bool),
            "developer": lambda v: isinstance(v, bool), "auto_update": lambda v: isinstance(v, bool),
            "screensaver_minutes": lambda v: v in (0, 2, 5, 10, 20, 30),
            "screen_off_minutes": lambda v: v in (0, 15, 30, 60, 120),
            "art_collection": lambda v: v in COLLECTIONS, "art_seconds": lambda v: v in (30, 90, 300, 900),
        }
        key, value = a["key"], a["value"]
        if key not in allowed or not allowed[key](value):
            raise Refused("That setting can't be changed to that.")
        self.store.settings[key] = value
        self.store.save()
        if key == "art_collection":
            self.art.collection = value
            self.spawn(self.new_art())

    async def op_finish_setup(self, a):
        if not self.store.data["profiles"]:
            raise Refused("Add your name first.")
        self.store.settings["setup_done"] = True
        self.last_input = time.monotonic()
        self.store.save()

    async def op_new_art(self, a):
        added = await self.new_art(force=True)
        return {"added": added}

    async def op_start_saver(self, a):
        self.last_input = time.monotonic()
        self.saver = True

    async def op_try_mode(self, a):
        self.need_admin()
        mode = a.get("mode")
        if mode is not None:
            mode = {k: int(mode[k]) for k in ("width", "height", "refresh")}
            if mode not in (self.screen_info or {}).get("modes", []):
                raise Refused("The TV no longer offers that mode.")
        await self.try_mode(mode)

    async def op_hdr(self, a):
        self.need_admin()
        choice = a["value"]
        if choice not in ("off", "apps", "always"):
            raise Refused("Choose one of the options.")
        screen = await self.sway.screen()
        if choice != "off" and not (screen and self.tv_has_hdr(screen)):
            raise Refused("The TV isn't offering HDR. Turn on its HDMI high-bandwidth setting (Samsung: Input Signal Plus) and check the adapter.")
        was = self.store.settings["hdr"]
        self.store.settings["hdr"] = choice
        if choice == "off":
            self.set_renderer(None)
            self.store.save()
            await self.use_hdr(False)
            await self.read_screen()
            return {"restart": False}
        if was != "off" and self.renderer == "vulkan":      # already proven to work
            self.store.save()
            await self.use_hdr(self.wants_hdr(None))
            await self.read_screen()
            return {"restart": False}
        if self.renderer == "vulkan":
            await self.start_hdr_trial()
            return {"trial": True}
        self.set_renderer("vulkan")
        self.store.data["hdr_pending"] = True
        self.spawn(self.restart_screen())
        return {"restart": True}

    async def op_keep_hdr(self, a):
        if self.hdr_trial:
            if self.trying:
                self.trying.cancel()
            await self.end_hdr_trial(keep=True)

    async def op_specs(self, a):
        self.need_admin()
        if not self.store.settings["developer"]:
            raise Refused("Turn on Developer mode first.")
        return await self.specs.read(self)

    async def op_keep_mode(self, a):
        if self.trying:
            self.trying.cancel()
            self.trying = None
            self.store.save()

    # Network, controllers and phones

    async def op_wifi_list(self, a):
        return await system.wifi_list()

    async def op_wifi_join(self, a):
        problem = await system.wifi_join(str(a["ssid"]), a.get("password") or None)
        if problem:
            raise Refused(problem)
        self.net = await system.network()

    async def op_find_controllers(self, a):
        return await system.bluetooth_find()

    async def op_pair_controller(self, a):
        if not await system.bluetooth_pair(str(a["mac"])):
            raise Refused("It didn't pair. Put it in pairing mode again, keep it close, then try again.")

    BUTTON_ACTIONS = ("back", "home", "menu", "ok", "playpause", "rewind", "forward", "captions",
                      "volume_up", "volume_down", "mute", "power", "none")

    async def op_learn_button(self, a):
        button = await self.controls.learn()
        if not button:
            raise Refused("No button press came through. Check that the remote is listed above, then try again.")
        return {**button, "now": self.store.data.get("buttons", {}).get(button["id"])}

    async def op_set_button(self, a):
        button, action = str(a["id"]), a.get("action")
        if not re.fullmatch(r"[sk][0-9a-f]{1,10}", button):
            raise Refused("Unknown button.")
        buttons = self.store.data.setdefault("buttons", {})
        if action is None:
            buttons.pop(button, None)           # back to what it did before
        elif action in self.BUTTON_ACTIONS or (action.startswith("app:") and self.app(action[4:])):
            buttons[button] = action
        else:
            raise Refused("That isn't something a button can do.")
        self.store.save()

    async def op_phone_code(self, a):
        address = phone.lan_address()
        if not address:
            raise Refused("Connect Nokaze TV to your home network first.")
        code = self.pairing.open()
        url = f"http://{address}:{os.environ.get('NOKAZE_PHONE_PORT', '7411')}/"
        return {"code": code, "url": url, "qr": phone.qr_svg(f"{url}#{code}"), "seconds": phone.CODE_LIFE}

    async def op_phone_close(self, a):
        self.pairing.close()

    async def op_forget_phone(self, a):
        self.need_admin()
        self.store.data["remotes"] = [r for r in self.store.data["remotes"] if r["id"] != a["id"]]
        self.store.save()
        for ws, remote in list(self.phones.items()):
            if remote["id"] == a["id"]:
                await ws.close()

    # System

    async def op_check_updates(self, a):
        self.need_admin()
        code, out = await system.helper("update", timeout=1800)
        self.os = await system.os_status()
        if code:
            log.warning("Update failed: %s", out[-500:])
            raise Refused("The update didn't download. Check the internet connection and try again.")
        return {"waiting": bool(self.os.get("waiting"))}

    async def op_roll_back(self, a):
        self.need_admin()
        code, out = await system.helper("rollback", timeout=120)
        if code:
            raise Refused("There's no earlier version to go back to.")
        await system.run("systemctl", "reboot")

    async def op_power(self, a):
        verb = {"sleep": "suspend", "restart": "reboot", "off": "poweroff"}.get(a["how"])
        if not verb:
            raise Refused("Unknown request.")
        if a["how"] == "sleep" and self.store.settings["auto_update"] and self.os.get("waiting") and not self.jobs:
            # A PC that only ever sleeps would never get its updates. Restart first, then sleep.
            await self.finish_update(sleep=True)
            return
        await self.close_app()
        await system.run("systemctl", verb)
        self.last_input = time.monotonic()

    async def op_time_zones(self, a):
        _, out = await system.run("timedatectl", "list-timezones", timeout=8)
        return [z for z in out.splitlines() if "/" in z and not z.startswith("Etc/")]

    async def op_time_zone(self, a):
        self.need_admin()
        zone = str(a["zone"])
        if not re.fullmatch(r"[A-Za-z0-9_+/-]+", zone):
            raise Refused("Choose a time zone from the list.")
        code, _ = await system.run("timedatectl", "set-timezone", zone, timeout=10)
        if code:
            raise Refused("The time zone couldn't be changed.")

    async def stop(self) -> None:
        await self.close_app()
        await self.surround.stop_sound()
        await self.surround.stop_loops()
        if self.shell and self.shell.returncode is None:
            try:
                os.killpg(self.shell.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for t in list(self.tasks):
            t.cancel()
