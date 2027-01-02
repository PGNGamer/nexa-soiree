"""Rules that must hold: refresh rates, parental controls, buttons, pairing, storage."""
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "system_files/usr/lib/nokaze"))
from nokaze_tv import art, controls, parental, phone, refresh, store, system  # noqa: E402


def modes(*hz, w=3840, h=2160):
    return [{"width": w, "height": h, "refresh": r} for r in hz]


TV = modes(120000, 119880, 100000, 60000, 59940, 50000, 30000, 24000, 23976)
at = lambda r: next(m for m in TV if m["refresh"] == r)


@pytest.mark.parametrize("fps,now,exact,want", [
    (24, 120000, False, None), (60, 120000, False, None), (30, 120000, False, None),
    (24000 / 1001, 120000, False, None),           # close enough, no black flash
    (24000 / 1001, 120000, True, 119880),
    (25, 120000, False, 100000), (50, 120000, False, 100000),
    (24, 60000, False, 120000), (24000 / 1001, 59940, True, 119880),
])
def test_refresh_choice(fps, now, exact, want):
    got = refresh.choose_mode(TV, at(now), fps, exact)
    assert (got and got["refresh"]) == want


def test_60hz_tv_drops_to_24_for_film():
    tv = modes(60000, 59940, 50000, 24000, 23976)
    assert refresh.choose_mode(tv, tv[0], 24)["refresh"] == 24000
    assert refresh.choose_mode(tv, tv[0], 25)["refresh"] == 50000


def test_never_changes_resolution_or_invents_modes():
    tv = modes(60000) + modes(120000, w=1920, h=1080)
    assert refresh.choose_mode(tv, tv[0], 24) is None


def test_best_mode_prefers_4k120_not_cinema_wide():
    tv = modes(60000, 120000) + modes(60000, w=4096) + modes(240000, w=1920, h=1080)
    assert refresh.best_mode(tv) == {"width": 3840, "height": 2160, "refresh": 120000}


@pytest.mark.parametrize("m,want", [(23.98, 24000 / 1001), (24.0, 24), (59.9, 60000 / 1001), (0, None), (37, None)])
def test_snap(m, want):
    assert refresh.snap_fps(m) == want


KID = {"id": "k", "name": "Mia", "kid": True, "allowed_apps": ["plex"], "daily_minutes": 60,
       "bedtime": {"start": "20:30", "end": "07:00"}}
NOON = datetime(2026, 12, 25, 12, 0)


def test_time_limit_bonus_and_reset():
    d = {"usage": {"2026-12-24": {"k": 9999}}, "bonus": {}}
    assert parental.remaining_seconds(d, KID, NOON) == 3600
    parental.add_usage(d, "k", 3600, NOON)
    assert "2026-12-24" not in d["usage"]
    assert "used up" in parental.blocked_reason(d, KID, {"id": "plex", "name": "Plex"}, NOON)
    parental.add_bonus(d, "k", 900, NOON)
    assert parental.blocked_reason(d, KID, None, NOON) is None


@pytest.mark.parametrize("h,m,shut", [(20, 29, False), (20, 30, True), (23, 59, True), (0, 0, True), (6, 59, True), (7, 0, False)])
def test_bedtime_crosses_midnight(h, m, shut):
    assert parental.in_bedtime(KID["bedtime"], datetime(2026, 12, 25, h, m)) is shut


def test_app_list():
    d = {"usage": {}, "bonus": {}}
    assert "isn't on" in parental.blocked_reason(d, KID, {"id": "netflix", "name": "Netflix"}, NOON)
    assert parental.blocked_reason(d, {"name": "Dad"}, {"id": "netflix", "name": "Netflix"}, NOON) is None


@pytest.mark.parametrize("url,ok", [
    ("https://www.netflix.com/browse", True), ("https://netflix.com", True), ("https://netflix.com.evil.io/", False),
    ("https://notnetflix.com", False), ("http://netflix.com", False), ("file:///etc/passwd", False),
    ("chrome://settings", False), ("https://evil.io/?netflix.com", False), ("https://netflix.com@evil.io/", False)])
def test_kids_stay_on_site(url, ok):
    assert parental.url_allowed(url, ["netflix.com"]) is ok


class Clock:
    t = 100.0

    def __call__(self):
        return self.t


def test_back_short_long_and_triple():
    c = Clock()
    b = controls.Buttons(c)
    assert b.press("back") == [] and b.release("back") == ["back"]
    c.t += 5
    b.press("back"); c.t += 0.9
    assert b.tick() == ["home"] and b.tick() == [] and b.release("back") == []
    c.t += 5
    got = []
    for _ in range(3):
        b.press("back"); c.t += .1; got += b.release("back"); c.t += .2
    assert got == ["back", "back", "home"]


def test_arrows_repeat_and_games_keep_their_buttons():
    c = Clock()
    b = controls.Buttons(c)
    assert b.press("up") == ["up"] and b.tick() == []
    c.t += .5
    assert b.tick() == ["up"]
    b.release("up"); c.t += 1
    assert b.tick() == []
    assert b.press("ok", game=True) == [] and b.press("home", game=True) == []
    assert b.tick(game=True) == []
    c.t += 1.3
    assert b.tick(game=True) == ["home"] and b.tick(game=True) == []


def test_device_types():
    assert controls.classify(0x1E, {"KEY_OK"}) == "remote"
    assert controls.classify(0x05, {"BTN_SOUTH", "BTN_START"}) == "gamepad"
    assert controls.classify(0x03, {"KEY_A", "KEY_ENTER"}) is None
    assert controls.curve(0.1) == 0 and controls.curve(1) == 1 and controls.curve(-1) == -1


def test_pin_and_throttle():
    h = store.hash_secret("1234")
    assert "1234" not in h and store.check_secret("1234", h) and not store.check_secret("1235", h)
    assert not store.check_secret("", None)
    c = Clock()
    t = store.Throttle(3, 60, c)
    for _ in range(3):
        t.record(False)
    assert t.wait() == 60
    c.t += 61
    assert t.wait() == 0


def test_pairing(tmp_path):
    c = Clock()
    s = store.Store(tmp_path / "s.json")
    p = phone.Pairing(s, c)
    with pytest.raises(ValueError):
        p.claim("000000", "x")
    code = p.open()
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    with pytest.raises(ValueError, match="match"):
        p.claim(wrong, "x")
    key = p.claim(code, "  My\nphone ")
    assert key not in (tmp_path / "s.json").read_text()
    assert p.check(key)["name"] == "Myphone" and not p.check("nope")
    with pytest.raises(ValueError):
        p.claim(code, "again")                       # one phone per code
    code = p.open()
    c.t += 181
    with pytest.raises(ValueError):
        p.claim(code, "late")
    code = p.open()
    for _ in range(5):
        with pytest.raises(ValueError):
            p.claim(wrong if wrong != code else "x", "guess")
    with pytest.raises(ValueError, match="Too many"):
        p.claim(code, "locked out")


def test_store_survives_damage(tmp_path):
    s = store.Store(tmp_path / "s.json")
    s.data["profiles"] = [{"id": "a"}]
    s.save(); s.save()
    assert oct((tmp_path / "s.json").stat().st_mode)[-3:] == "600"
    (tmp_path / "s.json").write_text('{"profiles": [{"i')
    assert store.Store(tmp_path / "s.json").data["profiles"] == [{"id": "a"}]


def test_reading_system_output():
    assert system.split_nmcli(r"wifi:connected:My\:Net") == ["wifi", "connected", "My:Net"]
    assert system.read_progress("Installing 2/4… ██ 50%  3 MB/s") == pytest.approx(.375)
    assert system.read_progress("Looking for matches") is None
    img = lambda v: {"image": {"version": v, "timestamp": "2026-12-20T03:00:00Z", "imageDigest": "sha256:" + v}}
    out = system.read_bootc(json.dumps({"status": {"booted": img("45.2"), "staged": None, "rollback": img("45.1")}}))
    assert out["current"]["version"] == "45.2" and out["waiting"] is None and out["previous"]["date"] == "2026-12-20"
    assert system.read_bootc("error") == {"supported": False}


def test_art_only_accepts_tv_shaped_pictures():
    import io
    from PIL import Image
    def jpg(w, h):
        b = io.BytesIO(); Image.new("RGB", (w, h), (120, 80, 40)).save(b, "JPEG"); return b.getvalue()
    assert art.prepare(jpg(2000, 3000)) is None and art.prepare(jpg(900, 600)) is None
    data, colors = art.prepare(jpg(5000, 3000))
    assert Image.open(io.BytesIO(data)).size == (3840, 2304) and colors["accent"].startswith("#")


def test_logos_from_websites():
    import io
    from PIL import Image, ImageDraw
    from nokaze_tv import icons
    page = icons.Links()
    page.feed('<link rel="shortcut icon" href="/a.ico"><link rel="apple-touch-icon" sizes="180x180" href="/b.png">'
              '<link rel="manifest" href="/m.json"><link rel="stylesheet" href="x.css">')
    assert page.icons == [(32, "/a.ico"), (180, "/b.png")] and page.manifest == "/m.json"

    def png(img):
        b = io.BytesIO(); img.save(b, "PNG"); return b.getvalue()
    square = Image.new("RGBA", (180, 180), "red")
    ring = Image.new("RGBA", (200, 200)); ImageDraw.Draw(ring).ellipse((20, 20, 180, 180), fill="blue")
    assert icons.tidy(png(square))[1] is True and icons.tidy(png(ring))[1] is False
    assert icons.tidy(png(Image.new("RGBA", (64, 64)))) is None          # fully transparent
    assert icons.tidy(png(Image.new("RGBA", (16, 16), "red"))) is None   # too small for a TV


def test_store_list_is_sound():
    apps = json.loads((Path(art.__file__).parent / "apps.json").read_text())
    assert len({a["id"] for a in apps}) == len(apps)
    for a in apps:
        assert a["name"] and a["cat"] and a["about"]
        if a["kind"] == "web":
            assert parental.url_allowed(a["url"], a["domains"]), a["id"]
        else:
            assert a["flatpak"].count(".") >= 2 and isinstance(a["args"], list)


def test_store_search_reads_only_safe_results():
    hits = system.read_hits({"hits": [
        {"app_id": "org.ok.App", "name": "Ok", "summary": None, "type": "desktop-application", "main_categories": ["game"]},
        {"app_id": "bad id; rm -rf", "name": "Bad"}, {"app_id": "org.x.Cli", "name": "x", "type": "console-application"}]})
    assert [h["flatpak"] for h in hits] == ["org.ok.App"] and hits[0]["game"]


def test_company_name_is_not_on_any_screen():
    """Only the logo shows. "Nokaze TV" in the code is swapped for the product name."""
    import re
    here = Path(art.__file__).parent
    code = re.sub(r"/\*.*?\*/", "", (here / "web/tv/app.js").read_text(), flags=re.S)
    for company in ("Nokaze", "Kuraboshi"):        # its earlier name and the one it has now
        assert company not in json.loads((here / "product.json").read_text())["name"]
        for f in (here / "art").glob("*.json"):
            assert company not in f.read_text()
        for f in [*(here / "web").rglob("*.html"), here / "web/remote/remote.js"]:
            assert company not in f.read_text(), f
        assert company not in code.replace("Nokaze TV", "")


def test_reads_hdr_from_the_tv():
    from nokaze_tv import hardware
    base = bytearray(128); base[:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"; base[17] = 35; base[21:23] = bytes((121, 68))
    base[54:72] = b"\0\0\0\xfc\0" + b"TEST TV\n     "
    blocks = bytes([0xE4, 6, 0b1101, 1, 128]) + bytes([0xE3, 5, 0xE0, 0]) + bytes([0x67, 0xD8, 0x5D, 0xC4, 1, 120, 0x80, 0x63]) + bytes([0x23, 0x57, 7, 0])
    ext = bytearray(128); ext[0], ext[1], ext[2] = 2, 3, 4 + len(blocks); ext[4:4 + len(blocks)] = blocks
    e = hardware.read_edid(bytes(base + ext))
    assert e["name"] == "TEST TV" and e["year"] == 2025 and e["hdr10"] and e["hlg"] and e["bt2020"]
    assert e["max_nits"] == 800 and e["frl"] == "48 Gbps" and e["tmds"] == 600 and e["audio"] == ["Dolby Digital Plus 8 ch"]
    assert not e["dolby_vision"]
    for junk in (b"", b"x" * 40, bytes(256), bytes(base), bytes(base) + b"\x02\x03\xff" + b"\xff" * 125):
        assert hardware.read_edid(junk)["hdr10"] is False


def test_reads_hardware_reports():
    from nokaze_tv import hardware
    dimm = "Memory Device\n\tSize: 16 GB\n\tLocator: DIMM A2\n\tType: DDR5\n\tSpeed: 5600 MT/s\n\tConfigured Memory Speed: 5200 MT/s\n\tManufacturer: Unknown\n\tPart Number: ABC  \n"
    assert hardware.read_dimms("x\n" + dimm + "Memory Device\n\tSize: No Module Installed\n") == ["DIMM A2: 16 GB, DDR5, 5200 MT/s, ABC"]
    va = "VAProfileAV1Profile0 : VAEntrypointVLD\nVAProfileHEVCMain10 : VAEntrypointVLD\nVAProfileH264High : VAEntrypointEncSlice\n"
    assert hardware.read_vainfo(va) == "AV1, HEVC 10-bit"
    assert hardware.size(16 * 2**30) == "16.0 GB" and hardware.size(None) == ""


# Updates that install themselves ------------------------------------------------

NIGHT = datetime(2026, 12, 28, 4, 10)
MOVIE, GAME = {"kind": "web"}, {"kind": "game"}


@pytest.mark.parametrize("now,idle,app,video,installing,sound,ok", [
    (NIGHT, 7200, None, False, False, False, True),
    (NIGHT, 7200, MOVIE, False, False, False, True),               # left open, but paused
    (NIGHT, 60, None, False, False, False, False),                 # someone is there
    (NIGHT, 7200, MOVIE, True, False, False, False),               # still watching
    (NIGHT, 7200, MOVIE, False, False, True, False),               # music with no picture
    (NIGHT, 7200, GAME, False, False, False, False),               # may not be saved
    (NIGHT, 7200, None, False, True, False, False),                # installing an app
    (NIGHT.replace(hour=2), 7200, None, False, False, False, False),
    (NIGHT.replace(hour=6), 7200, None, False, False, False, False),
    (NIGHT.replace(hour=20), 7200, None, False, False, False, False),
])
def test_only_restarts_when_nobody_would_notice(now, idle, app, video, installing, sound, ok):
    from nokaze_tv import updates
    assert (updates.why_wait(now, idle, app, video, installing, sound) is None) == ok


def test_notices_sound(tmp_path):
    from nokaze_tv import updates
    (tmp_path / "a").write_text("closed\n")
    assert not updates.sound_playing(str(tmp_path / "*"))
    (tmp_path / "b").write_text("state: RUNNING\nowner_pid   : 1234\n")
    assert updates.sound_playing(str(tmp_path / "*"))


def make_core(tmp_path, monkeypatch, waiting=True):
    """A real Core with no screen. Returns it and the list of commands it ran."""
    import asyncio
    from nokaze_tv import core as c
    ran = []

    async def run(*cmd, **kw):
        ran.append(" ".join(cmd))
        return (3, "inactive") if "is-active" in cmd else (0, "")

    async def helper(verb, timeout=60):
        ran.append(verb)
        return 0, json.dumps({"status": {"booted": {"image": {"imageDigest": "a"}}, "staged": {"image": {"imageDigest": "b"}} if waiting else None}})
    real_sleep = asyncio.sleep
    monkeypatch.setattr(c.system, "run", run)
    monkeypatch.setattr(c.system, "helper", helper)
    monkeypatch.setattr(c.updates, "sound_playing", lambda: False)
    monkeypatch.setattr(c.asyncio, "sleep", lambda s: real_sleep(0))
    core = c.Core(tmp_path / "data", tmp_path / "cache")

    async def sway(cmd):
        ran.append("sway " + cmd)
        return True
    core.sway.run = sway
    return core, ran


def go(coro):
    import asyncio
    return asyncio.run(coro)


async def a_few_rounds(core):
    import asyncio
    task = asyncio.create_task(core.loop_update())
    for _ in range(60):
        await asyncio.sleep(0)
    task.cancel()


@pytest.mark.parametrize("quiet,on,waiting,restarts", [
    (True, True, True, True), (False, True, True, False), (True, False, True, False), (True, True, False, False)])
def test_night_update(tmp_path, monkeypatch, quiet, on, waiting, restarts):
    from nokaze_tv import core as c
    core, ran = make_core(tmp_path, monkeypatch, waiting)
    core.store.settings["auto_update"] = on
    monkeypatch.setattr(c.updates, "why_wait", lambda *a: None if quiet else "busy")
    go(a_few_rounds(core))
    assert ("systemctl reboot" in ran) == restarts


def test_sleep_finishes_a_waiting_update_first(tmp_path, monkeypatch):
    core, ran = make_core(tmp_path, monkeypatch)
    core.os = {"waiting": {"digest": "b"}}
    go(core.op_power({"how": "sleep"}))
    assert "systemctl reboot" in ran and "systemctl suspend" not in ran

    # After the restart it stays dark and goes to sleep, once.
    core, ran = make_core(tmp_path, monkeypatch)
    core.tv_clients.add(1)
    go(core.mark_healthy())
    assert ran == ["sway output * power off", "healthy", "systemctl suspend"]
    core, ran = make_core(tmp_path, monkeypatch)
    core.tv_clients.add(1)
    go(core.mark_healthy())
    assert ran == ["healthy"]


def test_a_button_after_the_update_keeps_it_awake(tmp_path, monkeypatch):
    from nokaze_tv import core as c
    core, ran = make_core(tmp_path, monkeypatch)
    core.store.data["after_update"] = {"at": c.time.time(), "sleep": True}
    core.tv_clients.add(1)

    async def press(seconds):
        await core.touch()
    monkeypatch.setattr(c.asyncio, "sleep", press)

    async def no_push(*a): pass
    core.push = no_push
    go(core.mark_healthy())
    assert "systemctl suspend" not in ran and "sway output * power on" in ran


def test_sleep_is_plain_sleep_without_an_update(tmp_path, monkeypatch):
    core, ran = make_core(tmp_path, monkeypatch)
    core.os = {"waiting": None}
    go(core.op_power({"how": "sleep"}))
    assert ran == ["systemctl suspend"]


@pytest.fixture
def pc(tmp_path):
    """The two root scripts, with a pretend bootc, skopeo and systemctl."""
    import os
    import subprocess
    tools, state, scripts = tmp_path / "bin", tmp_path / "state", tmp_path / "scripts"
    for d in (tools, state, scripts):
        d.mkdir()
    fake = {
        "bootc": f'''#!/bin/bash
cd {tmp_path}
case "$1" in
  status) printf '{{"spec":{{"image":{{"image":"ghcr.io/x/y:latest"}}}},"status":{{"booted":{{"image":{{"imageDigest":"%s"}}}},"rollback":{{"image":{{"imageDigest":"%s"}}}}}}}}' "$(cat booted)" "$(cat previous)" ;;
  *) echo "bootc $1" >> ran ;;
esac''',
        "skopeo": f'#!/bin/bash\ncat {tmp_path}/online', "systemctl": f'#!/bin/bash\necho "systemctl ${{@: -1}}" >> {tmp_path}/ran',
    }
    for name, text in fake.items():
        (tools / name).write_text(text)
        (tools / name).chmod(0o755)
    folder = Path(art.__file__).parents[3] / "libexec/nokaze"
    for name in ("nokaze-system", "nokaze-boot-check"):
        text = (folder / name).read_text().replace("${NOKAZE_TEST_PATH:-}", "").replace("PATH=/usr/sbin", f"PATH={tools}:/usr/sbin")
        (scripts / name).write_text(text)

    class PC:
        def __setitem__(self, name, value): (tmp_path / name).write_text(value)
        def saved(self, name): return (state / name).read_text().strip() if (state / name).exists() else None

        def __call__(self, script, *args):
            (tmp_path / "ran").write_text("")
            subprocess.run(["bash", scripts / script, *args], check=True, env={**os.environ, "NOKAZE_STATE_DIR": str(state)})
            return (tmp_path / "ran").read_text().split("\n")[:-1]
    p = PC()
    p["booted"], p["previous"], p["online"] = "old", "older", "new"
    return p


def test_broken_update_goes_back_and_stays_back(pc):
    pc("nokaze-system", "healthy")
    assert pc("nokaze-system", "nightly") == ["bootc upgrade"]
    pc["booted"], pc["previous"] = "new", "old"
    for _ in range(3):                                      # the home screen never opens
        assert pc("nokaze-boot-check") == []
        assert pc("nokaze-boot-check", "late") == ["systemctl reboot"]
    assert pc("nokaze-boot-check") == ["bootc rollback", "systemctl reboot"]
    pc["booted"], pc["previous"] = "old", "new"
    assert pc("nokaze-boot-check") == [] and pc("nokaze-boot-check", "late") == []
    assert pc("nokaze-system", "nightly") == []               # not the broken one again
    pc["online"] = "newer"
    assert pc("nokaze-system", "nightly") == ["bootc upgrade"] and pc.saved("skip") is None


def test_good_update_is_left_alone(pc):
    pc("nokaze-system", "healthy")
    pc["booted"], pc["previous"] = "new", "old"
    pc("nokaze-boot-check")
    pc("nokaze-system", "healthy")
    assert pc("nokaze-boot-check", "late") == [] and pc("nokaze-boot-check") == []


def test_first_start_never_restarts_itself(pc):
    """With no working version to go back to, restarting would only loop."""
    for _ in range(6):
        assert pc("nokaze-boot-check") == [] and pc("nokaze-boot-check", "late") == []


def test_going_back_by_hand_skips_that_version(pc):
    pc["booted"], pc["online"] = "new", "new"
    assert pc("nokaze-system", "rollback") == ["bootc rollback"]
    assert pc("nokaze-system", "nightly") == []
    assert pc("nokaze-system", "update") == ["bootc upgrade"]     # asking for it still works


def test_old_name_is_moved_once(tmp_path):
    """A PC installed under the company's earlier name keeps everything."""
    import os
    import subprocess
    r = tmp_path
    for d in ("etc", "usr/lib", "var/lib/nexa", "var/lib/systemd/linger", "var/home/nexa/.local/share/nexa",
              "var/home/nexa/.var/app/com.google.Chrome/nexa", "var/home/nokaze", "var/lib/nokaze"):
        (r / d).mkdir(parents=True)
    (r / "etc/passwd").write_text("root:x:0:0::/root:/bin/bash\nowner:x:1000:1000::/var/home/owner:/bin/bash\n"
                                  "nexa:x:974:974:TV:/var/home/nexa:/bin/bash\nnokaze:x:973:973:TV:/var/home/nokaze:/bin/bash\n")
    (r / "etc/shadow").write_text("root:!::0:99999:7:::\nowner:!::0:99999:7:::\nnexa:!::0:99999:7:::\nnokaze:!::0:99999:7:::\n")
    (r / "etc/group").write_text("root:x:0:\nowner:x:1000:\nnexa:x:974:\nnokaze:x:973:\ninput:x:104:nexa,nokaze\nvideo:x:39:nexa\naudio:x:63:nexa\n")
    (r / "etc/gshadow").write_text("")
    (r / "usr/lib/group").write_text("render:x:105:\n")
    (r / "var/lib/nexa/good").write_text("abc")
    (r / "var/lib/systemd/linger/nexa").write_text("")
    (r / "var/home/nexa/.local/share/nexa/state.json").write_text("{}")
    script = Path(art.__file__).parents[3] / "libexec/nokaze/nokaze-rename"
    for _ in range(2):          # the second run must change nothing
        subprocess.run(["bash", script], check=True, env={**os.environ, "RENAME_ROOT": str(r)})
        users = (r / "etc/passwd").read_text()
        assert "nokaze:x:974:974:TV:/var/home/nokaze:" in users and "nexa" not in users and "973" not in users
        groups = (r / "etc/group").read_text()
        assert "nexa" not in groups and "nokaze:x:974:" in groups
        for g in ("input", "video", "render", "audio"):
            assert any(l.startswith(g + ":") and l.endswith("nokaze") for l in groups.splitlines()), g
        assert (r / "var/home/nokaze/.local/share/nokaze/state.json").read_text() == "{}"
        assert (r / "var/lib/nokaze/good").read_text() == "abc"
        # the old places still lead to the same files, for an older version
        assert (r / "var/home/nexa").is_symlink() and (r / "var/lib/nexa/good").read_text() == "abc"
        assert (r / "var/home/nexa/.local/share/nexa/state.json").exists()
        assert (r / "var/home/nokaze/.var/app/com.google.Chrome/nokaze").is_dir()
        assert (r / "var/lib/systemd/linger/nokaze").exists()
    # A PC installed under the new name: nothing to do, nothing made
    fresh = tmp_path / "fresh"
    (fresh / "etc").mkdir(parents=True)
    (fresh / "etc/passwd").write_text("nokaze:x:1000:1000:TV:/var/home/nokaze:/bin/bash\n")
    subprocess.run(["bash", script], check=True, env={**os.environ, "RENAME_ROOT": str(fresh)})
    assert not (fresh / "var").exists()


def test_bluetooth_remotes():
    BT = 0x05
    arrows = {"KEY_UP", "KEY_DOWN", "KEY_LEFT", "KEY_RIGHT", "KEY_ENTER"}
    letters = {"KEY_Q", "KEY_W", "KEY_E", "KEY_A"}
    # a remote that honestly lists only its own buttons
    assert controls.classify(BT, arrows | {"KEY_BACK"}, "RemoteG") == "remote"
    # its second half: Back, Home and volume
    assert controls.classify(BT, {"KEY_BACK", "KEY_HOMEPAGE", "KEY_VOLUMEUP"}, "Some Brand Consumer Control") == "remote"
    # one that claims to be a whole keyboard, known by its name
    assert controls.classify(BT, arrows | letters, "Hisense Remote Keyboard") == "remote"
    assert controls.classify(BT, arrows | letters, "ERF3A90") == "remote"
    # a real keyboard must keep typing, and a mouse is not a remote
    assert controls.classify(BT, arrows | letters, "Logitech K380") is None
    assert controls.classify(BT, {"BTN_LEFT", "KEY_BACK"}, "MX Anywhere") is None
    assert controls.classify(0x03, arrows | {"KEY_BACK"}, "USB thing") is None
    assert controls.classify(BT, {"BTN_SOUTH", "BTN_START"}, "Pad") == "gamepad"


def test_remote_volume_repeats_and_power():
    t = [0.0]
    b = controls.Buttons(lambda: t[0])
    assert b.press("volume_up") == ["volume_up"]
    t[0] = 1.0
    assert b.tick() == ["volume_up"]            # held down
    assert b.release("volume_up") == []
    assert controls.REMOTE_KEYS["KEY_POWER"] == "power" and controls.REMOTE_KEYS["KEY_MUTE"] == "mute"


def test_remote_buttons_reach_the_tv(tmp_path, monkeypatch):
    core, ran = make_core(tmp_path, monkeypatch)
    core.os = {"waiting": None}
    go(core.action("volume_up"))
    go(core.action("mute"))
    assert ran == ["wpctl set-volume -l 1 @DEFAULT_AUDIO_SINK@ 5%+", "wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle"]

    async def awake(): return False
    core.touch = awake
    go(core.action("power"))
    assert ran[-1] == "systemctl suspend"


def test_finds_remotes_when_searching():
    from nokaze_tv import system
    assert system.is_input("8BitDo Pro 2", "Icon: input-gaming")
    assert system.is_input("B0-12", "UUID: Human Interface Device    (00001812-0000-1000-8000-00805f9b34fb)")
    assert system.is_input("Hisense RC", "")
    assert system.is_input("x", "Appearance: 0x0180")
    assert not system.is_input("Kitchen Speaker", "Icon: audio-card")


MAC = "54:03:84:10:96:3D"


def test_pairing_starts_when_the_remote_is_heard():
    from nokaze_tv.system import Pairing
    p = Pairing(MAC)
    p.asked = 0.0                                     # "pair" was typed at the start
    assert p.read(f"[CHG] Device {MAC} RSSI: 0xffffffc0 (-64)", 1.0) == []         # too soon to ask again
    assert p.read("Failed to pair: org.bluez.Error.ConnectionAttemptFailed", 2.0) == []
    assert p.read("[CHG] Device AA:AA:AA:AA:AA:AA RSSI: 0xffffffb0 (-80)", 3.0) == []   # somebody else's
    assert p.read(f"\x1b[0;93m[CHG]\x1b[0m Device {MAC} RSSI: 0xffffffc0 (-64)", 3.0) == [f"pair {MAC}"]
    assert p.read(f"pair {MAC}", 3.1) == []            # our own typing, echoed back
    assert p.read(f"[CHG] Device {MAC} Paired: yes", 5.0) == [f"trust {MAC}", f"connect {MAC}"]
    assert p.read("Pairing successful", 5.1) == [] and p.paired
    assert p.read(f"[CHG] Device {MAC} RSSI: 0xffffffc0 (-64)", 20.0) == []         # nothing more to do


def test_pairing_through_a_pretend_bluetooth_tool(tmp_path, monkeypatch):
    """The real thing, typing into a terminal, with a stand-in for bluetoothctl."""
    from nokaze_tv import system
    tool = tmp_path / "bluetoothctl"
    tool.write_text(f"""#!/bin/bash
if [ "$1" = info ]; then echo "Paired: yes"; echo "Connected: yes"; exit 0; fi
[ $# -gt 0 ] && exit 0
echo "Agent registered"
tries=0
while read -r line; do
  echo "$line" >> {tmp_path}/typed
  case "$line" in
    "scan on") echo "Discovery started"; echo "[NEW] Device AA:AA:AA:AA:AA:AA Speaker" ;;
    pair*) tries=$((tries+1))
       if [ $tries -lt 3 ]; then echo "Failed to pair: org.bluez.Error.ConnectionAttemptFailed"; (sleep 0.4; echo "[CHG] Device {MAC} RSSI: 0xffffffc0 (-64)") &
       else echo "[CHG] Device {MAC} Paired: yes"; echo "Pairing successful"; fi ;;
    quit) exit 0 ;;
  esac
done
""")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:" + os.environ["PATH"])
    p = system.Pairing(MAC, seconds=20, pause=0.2)
    assert go(p.run())
    typed = (tmp_path / "typed").read_text().split("\n")
    assert typed.count(f"pair {MAC}") == 3 and f"trust {MAC}" in typed and f"connect {MAC}" in typed
    assert typed[-2] == "quit"
    # and one that is never heard gives up
    (tmp_path / "typed").unlink()
    tool.write_text("#!/bin/bash\nwhile read -r line; do [ \"$line\" = quit ] && exit 0; done\n")
    assert not go(system.Pairing(MAC, seconds=2).run())
    assert not go(system.bluetooth_pair("nonsense; rm -rf"))


def test_volume_is_turned_up_once(tmp_path, monkeypatch):
    core, ran = make_core(tmp_path, monkeypatch)
    go(core.full_volume())
    go(core.full_volume())
    assert ran == ["wpctl set-volume @DEFAULT_AUDIO_SINK@ 1.0", "wpctl set-mute @DEFAULT_AUDIO_SINK@ 0"]


@pytest.mark.parametrize("titles,back", [
    (["Steam Big Picture Mode"], False), (["Steam"], True), (["Steam", "Steam Big Picture Mode"], False),
    (["Sign in to Steam"], False), (["Hades"], False)])
def test_steam_stays_in_big_picture(tmp_path, monkeypatch, titles, back):
    import asyncio
    core, ran = make_core(tmp_path, monkeypatch)
    core.running = {"app": core.app("steam"), "started": -1000.0}

    async def windows():
        return [{"title": t} for t in titles]
    core.app_windows = windows

    async def rounds():
        task = asyncio.create_task(core.loop_steam())
        for _ in range(40):
            await asyncio.sleep(0)
        task.cancel()
    go(rounds())
    asked = [c for c in ran if "steam://open/bigpicture" in c]
    assert len(asked) == (1 if back else 0)         # and only once, not on every look


def test_remote_buttons_can_be_given_a_job():
    chosen = {}
    c = controls.Controls(None, None, None, lambda: "home", lambda: chosen)
    entry = {"skip": set()}
    # a named button does its usual thing
    assert c.remote_action(entry, 158, ["KEY_BACK"], True) == "back"
    # a button Linux has no name for: nothing, until the owner picks
    entry["scan"] = 0xc0077
    assert c.remote_action(entry, 240, ["KEY_UNKNOWN"], True) is None
    assert c.last_button == {"id": "sc0077", "name": "KEY_UNKNOWN"}
    chosen["sc0077"] = "app:youtube"
    entry["scan"] = 0xc0077
    assert c.remote_action(entry, 240, ["KEY_UNKNOWN"], True) == "app:youtube"
    # a second nameless button stays separate, and "none" switches a button off
    entry["scan"] = 0xc0078
    assert c.remote_action(entry, 240, ["KEY_UNKNOWN"], True) is None
    chosen["k158"] = "none"
    assert c.remote_action(entry, 158, ["KEY_BACK"], True) is None
    assert controls.REMOTE_KEYS["KEY_SUBTITLE"] == "captions"
    assert controls.classify(0x05, {"KEY_UNKNOWN"}, "Hisense") == "remote"
    assert controls.classify(0x05, {"KEY_UNKNOWN"}, "Some Keyboard") is None


def test_learning_a_button_takes_one_press():
    c = controls.Controls(None, None, None, lambda: "home")
    entry = {"skip": set()}

    async def learn():
        waiting = asyncio.create_task(c.learn(5))
        await asyncio.sleep(0)
        entry["scan"] = 0x70029
        assert c.remote_action(entry, 1, ["KEY_ESC"], True) is None       # swallowed, press and release
        assert c.remote_action(entry, 1, ["KEY_ESC"], False) is None
        got = await waiting
        assert c.remote_action(entry, 1, ["KEY_ESC"], True) == "back"     # and normal again
        return got
    assert go(learn()) == {"id": "s70029", "name": "KEY_ESC"}
    assert go(controls.Controls(None, None, None, lambda: "home").learn(0.05)) is None


def test_button_choices_are_saved_and_used(tmp_path, monkeypatch):
    core, ran = make_core(tmp_path, monkeypatch)
    go(core.op_set_button({"id": "sc0077", "action": "app:youtube"}))
    go(core.op_set_button({"id": "k158", "action": "back"}))
    assert core.controls.custom() == {"sc0077": "app:youtube", "k158": "back"}
    go(core.op_set_button({"id": "k158", "action": None}))
    assert core.controls.custom() == {"sc0077": "app:youtube"}
    for bad in ({"id": "sc0077", "action": "rm -rf"}, {"id": "../x", "action": "back"}, {"id": "k1", "action": "app:nope"}):
        with pytest.raises(Exception):
            go(core.op_set_button(bad))

    opened, keys = [], []

    async def launch(app): opened.append(app)
    async def awake(): return False
    async def key(name): keys.append(name)
    core.launch, core.touch = launch, awake
    core.sink = type("Keys", (), {"key": staticmethod(key)})()
    go(core.action("app:youtube"))
    assert opened == ["youtube"]
    core.front = "app"
    go(core.action("captions"))
    assert keys == ["c"]


def test_film_rate_never_goes_above_what_works():
    tv = modes(60000, 120000, 24000)
    assert refresh.choose_mode(tv, tv[0], 24, ceiling=60000)["refresh"] == 24000      # not the untried 120
    assert refresh.choose_mode(modes(60000, 120000), modes(60000)[0], 24, ceiling=60000) is None
    assert refresh.choose_mode(tv, tv[0], 24)["refresh"] == 120000                    # no limit known


def test_start_keeps_the_screens_own_mode(tmp_path, monkeypatch):
    """A TV can list 4K at 120 Hz on a port or cable that can't carry it."""
    core, ran = make_core(tmp_path, monkeypatch)
    own = {"width": 3840, "height": 2160, "refresh": 60000}
    screen = {"name": "HDMI-A-1", "active": True, "current_mode": dict(own), "scale": 2.0,
              "modes": modes(60000, 120000) + modes(60000, w=1920, h=1080)}
    sets = []

    async def get(): return screen
    async def set_mode(name, mode): sets.append(mode["refresh"]); screen["current_mode"] = dict(mode)
    async def nothing(*a, **k): return None
    core.sway.screen, core.sway.set_mode, core.use_hdr = get, set_mode, nothing
    go(core.home_screen_mode(force=False))
    assert sets == [] and core.home_mode == own
    # a film switched the rate; coming home goes back to the screen's own mode, not the fastest
    screen["current_mode"]["refresh"] = 24000
    go(core.home_screen_mode())
    assert sets == [60000]
    # the owner picked 120 Hz in Settings and kept it
    core.store.settings["screen_mode"] = {"width": 3840, "height": 2160, "refresh": 120000}
    go(core.home_screen_mode())
    assert sets == [60000, 120000] and core.ceiling() == 120000


def test_a_remote_that_forgot_the_pc_is_paired_afresh():
    from nokaze_tv.system import Pairing
    p = Pairing(MAC)
    p.asked = 0.0
    assert p.read("Failed to pair: org.bluez.Error.AlreadyExists", 1.0) == [f"trust {MAC}", f"connect {MAC}"]
    assert p.read(f"[CHG] Device {MAC} RSSI: 0xffffffc0 (-64)", 6.0) == []        # still waiting on connect
    assert p.read("Failed to connect: org.bluez.Error.Failed le-connection-abort-by-local", 9.0) == [f"remove {MAC}"]
    assert not p.paired
    assert p.read(f"[NEW] Device {MAC} Hisense", 10.0) == [f"pair {MAC}"]
    assert p.read("Pairing successful", 12.0) == [f"trust {MAC}", f"connect {MAC}"] and p.paired
    # one that still remembers the PC only needs connecting
    p = Pairing(MAC)
    p.read("Failed to pair: org.bluez.Error.AlreadyExists", 1.0)
    assert p.read("Connection successful", 3.0) == [] and p.paired


def test_startup_menu_is_hidden_safely(tmp_path):
    import subprocess
    script = Path(art.__file__).parents[3] / "libexec/nokaze/nokaze-boot-menu"
    run = lambda: subprocess.run(["bash", script], check=True, capture_output=True, text=True,
                                 env={**os.environ, "BOOT_MENU_DIR": str(tmp_path)}).stdout
    assert run() == ""                                          # no menu file: not this kind of PC
    (tmp_path / "grub.cfg").write_text("set timeout=1\nblscfg\n")
    assert "stays visible" in run() and not (tmp_path / "custom.cfg").exists()
    (tmp_path / "grub.cfg").write_text("set timeout=1\nif [ -f $prefix/custom.cfg ]; then\n  source $prefix/custom.cfg\nfi\n")
    assert "now hidden" in run()
    text = (tmp_path / "custom.cfg").read_text()
    assert "timeout_style=hidden" in text and "timeout=1" in text
    assert run() == "" and sorted(p.name for p in tmp_path.iterdir()) == ["custom.cfg", "grub.cfg"]


def test_a_service_logo_comes_from_its_own_website(tmp_path):
    """YouTube's player and Plex's player carry their own pictures. The logo on
    the home screen is the service's, and the package's is only the fallback."""
    import io
    from aiohttp import web
    from PIL import Image
    from nokaze_tv import icons

    def png(color):
        b = io.BytesIO(); Image.new("RGBA", (192, 192), color).save(b, "PNG"); return b.getvalue()

    def color(folder):
        return Image.open(folder / "tube.png").convert("RGB").getpixel((5, 5))
    packages = tmp_path / "flatpak"
    (packages / "512x512/apps").mkdir(parents=True)
    (packages / "512x512/apps/org.player.Tube.png").write_bytes(png("blue"))
    up = {"site": True}

    async def home(request):
        if not up["site"]:
            raise web.HTTPForbidden()
        return web.Response(text='<link rel="icon" sizes="192x192" href="/logo.png">', content_type="text/html")

    async def logo(request):
        return web.Response(body=png("red"), content_type="image/png")

    async def scene():
        site = web.Application()
        site.add_routes([web.get("/", home), web.get("/logo.png", logo)])
        runner = web.AppRunner(site)
        await runner.setup()
        server = web.TCPSite(runner, "127.0.0.1", 0)
        await server.start()
        port = runner.addresses[0][1]
        app = {"id": "tube", "name": "Tube", "flatpak": "org.player.Tube", "logo": f"http://127.0.0.1:{port}/"}
        plain = {"id": "tube", "name": "Tube", "flatpak": "org.player.Tube"}

        box = icons.Icons(tmp_path / "a", [packages], allow_http=True)
        assert await box.update([plain]) == 1 and color(box.folder) == (0, 0, 255)
        assert box.fresh(plain) and not box.fresh(app)       # saved before the app had a logo page
        assert await box.update([app]) == 1 and color(box.folder) == (255, 0, 0)
        assert box.fresh(app) and await box.update([app]) == 0

        up["site"] = False                                   # the website turns the PC away
        box = icons.Icons(tmp_path / "b", [packages], allow_http=True)
        assert await box.update([app]) == 1 and color(box.folder) == (0, 0, 255)
        meta = json.loads((box.folder / "tube.json").read_text())
        assert box.fresh(app) and 0 < meta["at"] + icons.KEEP_DAYS * 86400 - __import__("time").time() <= 86400
        await runner.cleanup()
    go(scene())


def test_tv_mode_enlarges_only_its_own_site(tmp_path):
    from nokaze_tv import tvmode
    apps = json.loads((Path(art.__file__).parent / "apps.json").read_text())
    crunchy = next(a for a in apps if a["id"] == "crunchyroll")
    names = tvmode.hosts(crunchy)
    assert names[0] == "www.crunchyroll.com" and "sso.crunchyroll.com" in names and "crunchyroll.com" in names
    assert not [a["id"] for a in apps if a.get("tv") and a["kind"] != "web"]

    file = tmp_path / "Default/Preferences"
    assert tvmode.set_zoom(tmp_path, names, 1.5)             # a profile that has never been opened
    levels = json.loads(file.read_text())["partition"]["per_host_zoom_levels"]["x"]
    assert set(levels) == set(names) and abs(1.2 ** levels["www.crunchyroll.com"]["zoom_level"] - 1.5) < 1e-6

    # A profile in use keeps everything else it had, such as another site's zoom.
    file.write_text(json.dumps({"profile": {"name": "Dad"}, "partition": {"per_host_zoom_levels": {"x": {
        "www.netflix.com": {"zoom_level": 1.0}}}}}))
    assert tvmode.set_zoom(tmp_path, names, 1.5)
    prefs = json.loads(file.read_text())
    assert prefs["profile"] == {"name": "Dad"}
    assert prefs["partition"]["per_host_zoom_levels"]["x"]["www.netflix.com"] == {"zoom_level": 1.0}
    before = file.read_text()
    assert tvmode.set_zoom(tmp_path, names, 1.5) and file.read_text() == before      # nothing to change

    file.write_text("{ damaged")
    assert not tvmode.set_zoom(tmp_path, names, 1.5) and file.read_text() == "{ damaged"


EPISODE = "https://www.crunchyroll.com/watch/GR3VWXP96/the-journeys-end"


@pytest.mark.parametrize("address,playing,done,want", [
    (EPISODE, True, None, True),
    (EPISODE, False, None, False),                          # nothing playing yet
    (EPISODE, True, EPISODE, False),                        # Back was pressed: stay out of full screen
    (EPISODE.replace("GR3VWXP96", "NEXT"), True, EPISODE, True),
    ("https://www.crunchyroll.com/", True, None, False),    # a preview on the front page
    ("https://www.crunchyroll.com/series/watchlist?x=/watch/", True, None, False),
])
def test_tv_mode_full_screen_rule(address, playing, done, want):
    from nokaze_tv import tvmode
    app = {"tv": {"fullscreen": "/watch/"}}
    assert tvmode.open_full_screen(app, address, playing, done) is want
    assert tvmode.open_full_screen({}, address, playing, done) is False


def test_tv_mode_opens_an_episode_full_screen_once(tmp_path, monkeypatch):
    core, ran = make_core(tmp_path, monkeypatch)
    keys, scripts = [], []

    class Keys:
        async def key(self, name):
            keys.append(name)

    class Page:
        address, full = EPISODE, False

        async def main(self):
            return {"url": self.address}

        async def evaluate(self, target, script):
            scripts.append(script)

        async def full_screen(self):
            return self.full
    core.sink, page = Keys(), Page()
    run = {"app": core.app("crunchyroll"), "page": page}

    core.video = {"playing": False}
    go(core.tv_mode(run))
    assert keys == [] and len(scripts) == 1                 # the outline goes on straight away
    core.video = {"playing": True}
    go(core.tv_mode(run))
    go(core.tv_mode(run))
    assert keys == ["f"]                                    # once, even after Back leaves full screen
    page.address, page.full = EPISODE.replace("GR3VWXP96", "NEXT"), True
    go(core.tv_mode(run))
    assert keys == ["f"]                                    # the next episode is already full screen
    page.address, page.full = "https://www.crunchyroll.com/", False
    go(core.tv_mode(run))
    assert keys == ["f"]


@pytest.mark.skipif(not os.environ.get("NOKAZE_BROWSER"), reason="needs a real browser: set NOKAZE_BROWSER to its command")
def test_tv_mode_in_a_real_browser(tmp_path):
    """The saved zoom gives a 1280-wide page on a 1920 screen, and the outline
    goes on once, also on a site that forbids added styles."""
    import shutil
    import socket
    import subprocess
    from aiohttp import web
    from nokaze_tv import cdp, tvmode

    def free():
        s = socket.socket(); s.bind(("127.0.0.1", 0)); n = s.getsockname()[1]; s.close(); return n

    async def home(request):
        return web.Response(text="<!doctype html><title>t</title><style>a{outline:none}</style><a id=a href=#x>One</a>",
                            content_type="text/html", headers={"Content-Security-Policy": "style-src 'self'"})

    async def scene():
        site = web.Application()
        site.add_routes([web.get("/", home)])
        runner = web.AppRunner(site)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        address = f"http://127.0.0.1:{runner.addresses[0][1]}/"
        seen = {}
        for name, zoom in (("plain", None), ("tv", 1.5)):
            profile, port = tmp_path / name, free()
            if zoom:
                assert tvmode.set_zoom(profile, tvmode.hosts({"url": address}), zoom)
            browser = subprocess.Popen(
                os.environ["NOKAZE_BROWSER"].split() + ["--headless=new", "--no-sandbox", f"--user-data-dir={profile}",
                f"--remote-debugging-port={port}", "--window-size=1920,1080", "--no-first-run", f"--app={address}"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                page, target = cdp.Page(port), None
                for _ in range(60):
                    await asyncio.sleep(0.5)
                    try:
                        target = await page.main()
                    except Exception:
                        continue
                    if target and target["url"] == address:
                        break
                await asyncio.sleep(1)
                seen[name] = await page.evaluate(target, "({w: innerWidth, dpr: devicePixelRatio})")
                if zoom:
                    first = await page.evaluate(target, tvmode.OUTLINE)
                    again = await page.evaluate(target, tvmode.OUTLINE)
                    await page.call(target, ("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Tab", "code": "Tab", "windowsVirtualKeyCode": 9}))
                    style = await page.evaluate(target, "getComputedStyle(document.activeElement).outlineStyle + ' ' + document.activeElement.id")
                    seen["outline"] = (first, again, style, await page.full_screen())
            finally:
                browser.terminate()
                browser.wait()
        await runner.cleanup()
        return seen
    seen = go(scene())
    assert seen["plain"] == {"w": 1920, "dpr": 1} and seen["tv"] == {"w": 1280, "dpr": 1.5}
    assert seen["outline"] == (True, False, "solid a", False)


@pytest.mark.parametrize("w,h,want", [
    (3840, 2160, "16:9"), (1920, 1080, "16:9"), (1366, 768, "16:9"), (1920, 1200, "16:10"), (2560, 1600, "16:10"),
    (1680, 1050, "16:10"), (1280, 800, "16:10"), (1024, 768, "4:3"), (1280, 1024, "5:4"), (3440, 1440, "21:9"),
    (4096, 2160, "17:9"), (2160, 1440, "3:2"), (1280, 768, "1280x768")])
def test_picture_shapes_have_names(w, h, want):
    assert refresh.shape(w, h) == want


def test_every_shape_the_screen_offers_is_listed():
    """A TV's long list of 4K rates used to push its smaller sizes off the list."""
    rates = (120000, 119880, 100000, 60000, 59940, 50000, 30000, 29970, 25000, 24000, 23976)
    tv = modes(*rates) + modes(*rates, w=4096) + modes(120000, 60000, w=2560, h=1440) + modes(*rates, w=1920, h=1080) \
        + modes(60000, w=1680, h=1050) + modes(60000, 75000, w=1280, h=800) + modes(60000, w=1024, h=768) + modes(60000, w=640, h=480)
    shown = refresh.listed(tv)
    sizes = list(dict.fromkeys((m["width"], m["height"]) for m in shown))
    assert sizes == [(4096, 2160), (3840, 2160), (2560, 1440), (1920, 1080), (1680, 1050), (1280, 800), (1024, 768)]
    assert [m["refresh"] for m in shown if m["width"] == 3840] == [120000, 100000, 60000, 50000, 30000]   # twins once

    on = {"width": 3840, "height": 2160, "refresh": 60000}
    found = {s["name"]: s["mode"] for s in refresh.shapes(shown, on)}
    assert list(found) == ["16:9", "16:10", "4:3"]                       # the cinema-wide 4K isn't offered as a shape
    assert found["16:9"] == on                                           # not the 120 Hz the cable may not carry
    assert found["16:10"] == {"width": 1680, "height": 1050, "refresh": 60000}
    slow = {s["name"]: s["mode"] for s in refresh.shapes(shown, {"width": 3840, "height": 2160, "refresh": 30000})}
    assert slow["16:10"]["refresh"] == 60000 and slow["16:9"]["refresh"] == 30000   # nothing slower: its slowest

    monitor = modes(60000, w=1920, h=1200) + modes(60000, w=1920, h=1080) + modes(60000, w=1600, h=1200)
    found = {s["name"]: s["mode"] for s in refresh.shapes(refresh.listed(monitor), {"width": 1920, "height": 1080, "refresh": 60000})}
    assert found["16:10"]["height"] == 1200 and found["16:9"]["height"] == 1080 and found["4:3"]["width"] == 1600


def test_settings_show_the_shape_and_can_switch_it(tmp_path, monkeypatch):
    core, ran = make_core(tmp_path, monkeypatch)
    monitor = modes(60000, w=1920, h=1200) + modes(60000, w=1920, h=1080)
    state = {"name": "HDMI-A-1", "make": "Acme", "model": "M16", "modes": monitor, "scale": 1,
             "current_mode": {"width": 1920, "height": 1080, "refresh": 60000}}

    async def screen():
        return state

    async def set_mode(name, mode):
        ran.append(f"mode {mode['width']}x{mode['height']}")
        state["current_mode"] = dict(mode)
    core.sway.screen, core.sway.set_mode = screen, set_mode
    core.session = {"admin": True}
    monkeypatch.setattr(core, "need_admin", lambda: None)
    go(core.home_screen_mode())
    info = core.screen_info
    assert info["shape"] == "16:9" and [s["name"] for s in info["shapes"]] == ["16:9", "16:10"]
    assert info["shape_of"] == {"1920x1200": "16:10", "1920x1080": "16:9"}
    wide = next(s["mode"] for s in info["shapes"] if s["name"] == "16:10")

    async def pick():
        await core.op_try_mode({"mode": wide})
        await core.op_keep_mode({}) if hasattr(core, "op_keep_mode") else None
    go(pick())
    assert "mode 1920x1200" in ran and core.screen_info["shape"] == "16:10"
    assert core.store.settings["screen_mode"] == wide


def test_versions_are_numbered():
    """1.0.55: two numbers chosen by hand, then the number of the build."""
    import re
    root = Path(__file__).parent.parent
    assert re.fullmatch(r"\d+\.\d+\n", (root / "VERSION").read_text())
    build = (root / ".github/workflows/build.yml").read_text()
    assert 'VERSION=$(tr -d \'[:space:]\' < VERSION).$GITHUB_RUN_NUMBER' in build
    assert 'org.opencontainers.image.version=$VERSION' in build and '${IMAGE%:*}:$VERSION' in build
    img = lambda v: {"image": {"version": v, "timestamp": "2026-12-30T17:00:00Z", "imageDigest": "sha256:" + v}}
    out = system.read_bootc(json.dumps({"status": {"booted": img("1.0.55"), "staged": img("1.0.56"), "rollback": img("2026.12.30")}}))
    assert (out["current"]["version"], out["waiting"]["version"], out["previous"]["version"]) == ("1.0.55", "1.0.56", "2026.12.30")


def test_logos_saved_by_an_older_version_are_fetched_again(tmp_path):
    from nokaze_tv import icons
    box = icons.Icons(tmp_path)
    app = {"id": "netflix", "name": "Netflix", "url": "https://www.netflix.com/browse"}
    (tmp_path / "netflix.json").write_text(json.dumps({"fills": False, "at": __import__("time").time()}))
    assert not box.fresh(app)                                # saved before logos recorded where they came from
    (tmp_path / "netflix.json").write_text(json.dumps({"fills": False, "at": __import__("time").time(), "from": None}))
    assert box.fresh(app)


def test_going_home_pauses_the_apps_own_video(tmp_path, monkeypatch):
    """YouTube's app doesn't hear the usual pause request, so its page is asked too."""
    core, ran = make_core(tmp_path, monkeypatch)
    paused = []

    class Page:
        async def pause(self):
            paused.append(True)
            return 1
    core.running, core.front = {"app": core.app("youtube"), "page": Page()}, "app"
    go(core.go_home())
    assert paused == [True] and "playerctl --all-players pause" in ran and core.front == "home"
    go(core.go_home())
    assert paused == [True]                                  # already home: nothing to pause

    class Gone:
        async def pause(self):
            raise ConnectionError("page closed")
    core.running, core.front = {"app": core.app("youtube"), "page": Gone()}, "app"
    go(core.go_home())
    assert core.front == "home"                              # a closed app can't stop Home


class Starter:
    """Stands in for the program that starts an app."""
    pid = 1

    async def wait(self):
        return 0


def test_an_app_whose_starter_hands_over_stays_open(tmp_path, monkeypatch):
    """Spotify and Steam start a second program and let the first one end."""
    from nokaze_tv import core as c
    core, ran = make_core(tmp_path, monkeypatch)
    listed = iter([True, True, False])

    async def app_running(name):
        return next(listed, False)
    monkeypatch.setattr(c.system, "app_running", app_running)
    looks = []

    async def windows():
        looks.append(core.running is not None)
        return [{"id": 1, "pid": 5, "title": "Spotify"}]
    core.app_windows = windows
    said = []

    async def toast(text):
        said.append(text)
    core.toast = toast
    run = {"app": core.app("spotify"), "proc": Starter(), "seen": True, "page": None}
    core.running, core.front = run, "app"
    go(core.watch(run))
    assert core.running is None and core.front == "home" and said == []     # closed only when the app itself went


def test_an_app_that_never_opens_says_why(tmp_path, monkeypatch):
    from nokaze_tv import core as c, hardware
    core, ran = make_core(tmp_path, monkeypatch)
    core.cache_dir.mkdir(parents=True, exist_ok=True)
    (core.cache_dir / "app.log").write_bytes(b"starting\n\n\x1b[31merror:\x1b[0m   no   display\n" + b"x" * 400 + b"\n")
    said = []

    async def toast(text):
        said.append(text)
    core.toast = toast
    run = {"app": core.app("spotify"), "proc": Starter(), "seen": False, "page": None}
    core.running, core.front = run, "app"
    go(core.watch(run))
    assert "closed before it could open" in said[0] and core.running is None
    assert core.failed["app"] == "Spotify" and core.failed["lines"][:2] == ["starting", "error: no display"]
    assert len(core.failed["lines"][2]) == 200                # long lines are cut for the screen
    rows = hardware.Specs._playing(None, core)["rows"]
    assert {"label": "Didn't open", "value": "Spotify, just now"} in rows
    assert {"label": "It said (2)", "value": "error: no display"} in rows
    assert c.system.last_lines(tmp_path / "missing") == []


def test_the_screen_rate_only_follows_what_is_being_watched(tmp_path, monkeypatch):
    """Changing rate blanks the TV, so previews, adverts and short clips don't do it."""
    core, ran = make_core(tmp_path, monkeypatch)
    state = {"name": "HDMI-A-1", "modes": modes(60000, 50000, 30000, 24000), "current_mode": {"width": 3840, "height": 2160, "refresh": 60000}}
    switched = []

    async def screen():
        return state

    async def set_mode(name, mode):
        switched.append(mode["refresh"])
        state["current_mode"] = dict(mode)
    core.sway.screen, core.sway.set_mode = screen, set_mode
    core.home_mode = dict(state["current_mode"])
    film = {"playing": True, "fps": 24.0, "rate": 1, "height": 2160, "wide": True, "long": True}

    def looks(video, times):
        core.video = video
        for _ in range(times):
            go(core.match_video())

    looks({**film, "wide": False}, 8)                        # a preview in a corner of YouTube
    looks({**film, "long": False}, 8)                        # an advert before the film
    assert switched == []
    looks(film, 3)
    assert switched == []                                    # not yet: the rate must hold for four looks
    looks(film, 1)
    assert switched == [24000]
    looks(film, 6)
    assert switched == [24000]                               # and then it stays

    core.store.settings["match_refresh"] = "exact"           # "Always exact": quicker, adverts included
    looks({**film, "fps": 50.0, "long": False}, 2)
    assert switched == [24000, 50000]
    looks({**film, "fps": 30.0, "wide": False}, 4)
    assert switched == [24000, 50000]                        # but still never for a preview
    looks({"playing": True, "fps": 30.0, "rate": 1}, 2)      # an older page that doesn't say: as before
    assert switched == [24000, 50000, 60000]


def test_one_core_serves_the_pc_and_the_raspberry_pi(tmp_path, monkeypatch):
    """The Pi image differs in a small settings file, not in a second copy of Soirée."""
    from nokaze_tv import core as c
    root = Path(__file__).parent.parent
    pi = json.loads((root / "pi/files/etc/nokaze/platform.json").read_text())
    monkeypatch.setattr(c.system, "run", lambda *a, **k: asyncio.sleep(0, (0, "")))
    box = c.Core(tmp_path / "d", tmp_path / "c", {k: pi[k] for k in ("web_command", "web_data", "built_in")})
    assert box.web_command == ["google-chrome-stable"] and "~" not in str(box.web_data)

    async def scene():
        box.installed = await c.system.installed_apps() | box.built_in
    go(scene())
    netflix = box.app("netflix")
    assert box.package(netflix) in box.installed            # the web player came with the system: nothing to install
    box.profile_id = "p1"
    args = box.web_args(netflix, 9000)
    assert f"--app={netflix['url']}" in args and "--kiosk" in args

    # An app with no ARM version is not offered on a Pi, and everything is offered on a PC.
    everything = json.loads((Path(art.__file__).parent / "apps.json").read_text())
    pc = c.Core(tmp_path / "d2", tmp_path / "c2", {"machine": "x86_64"})
    arm = c.Core(tmp_path / "d3", tmp_path / "c3", {"machine": "aarch64"})
    assert len(pc.catalog) == len(everything)
    assert {a["id"] for a in everything} - {a["id"] for a in arm.catalog} == {a["id"] for a in everything if "aarch64" not in a.get("only", ["aarch64"])}
    assert all(a["kind"] != "web" for a in everything if a.get("only"))     # websites run anywhere


# --- Yuki, the optional assistant ------------------------------------------------

@pytest.mark.parametrize("typed,want", [
    ("192.168.1.20", "https://192.168.1.20:8765/"), (" 192.168.1.20:9000/ ", "https://192.168.1.20:9000/"),
    ("https://Yuki.local", "https://yuki.local:8765/"), ("https://10.0.0.5:8765/", "https://10.0.0.5:8765/")])
def test_yukis_address_can_be_typed_the_short_way(typed, want):
    from nokaze_tv import yuki
    assert yuki.address(typed) == want


@pytest.mark.parametrize("typed", ["", "http://192.168.1.20", "ftp://x", "192.168.1.20:99999", "my server", "https://"])
def test_a_wrong_address_for_yuki_is_refused(typed):
    from nokaze_tv import yuki
    with pytest.raises(ValueError):
        yuki.address(typed)


@pytest.fixture
def yuki_server(tmp_path):
    """A stand-in for Yuki's server: its own signer, and a certificate signed by it, made the way hers are."""
    import ssl
    import subprocess

    def sh(*cmd, **kw):
        return subprocess.run(cmd, check=True, capture_output=True, cwd=tmp_path, **kw).stdout
    sh("openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "ca.key")
    sh("openssl", "req", "-x509", "-new", "-key", "ca.key", "-days", "30", "-subj", "/CN=Home assistant (this house only)", "-out", "ca.crt")
    sh("openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "server.key")
    sh("openssl", "req", "-new", "-key", "server.key", "-subj", "/CN=Home assistant", "-out", "server.csr")
    (tmp_path / "ext").write_text("subjectAltName=IP:127.0.0.1\n")
    sh("openssl", "x509", "-req", "-in", "server.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial", "-days", "30", "-extfile", "ext", "-out", "leaf.crt")
    (tmp_path / "server.crt").write_bytes((tmp_path / "leaf.crt").read_bytes() + (tmp_path / "ca.crt").read_bytes())
    print_of = sh("openssl", "x509", "-in", "ca.crt", "-noout", "-fingerprint", "-sha256").decode().split("=")[1].replace(":", "").strip()
    key = sh("openssl", "x509", "-in", "ca.crt", "-noout", "-pubkey")
    der = subprocess.run(["openssl", "pkey", "-pubin", "-outform", "der"], input=key, check=True, capture_output=True).stdout
    import base64
    import hashlib
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp_path / "server.crt", tmp_path / "server.key")
    return {"tls": ctx, "code": "-".join(print_of[i:i + 4] for i in range(0, 16, 4)),
            "pin": base64.b64encode(hashlib.sha256(der).digest()).decode()}


def test_yukis_safety_code_and_key_are_read_from_her_server(yuki_server):
    """The code must be the one her installer prints, and the key the one the browser will be told to accept."""
    from nokaze_tv import yuki

    async def scene():
        async def hello(reader, writer):
            writer.close()
        server = await asyncio.start_server(hello, "127.0.0.1", 0, ssl=yuki_server["tls"])
        port = server.sockets[0].getsockname()[1]
        found = await yuki.look(f"https://127.0.0.1:{port}/")
        server.close()
        with pytest.raises(yuki.Unreachable):
            await yuki.look(f"https://127.0.0.1:{port}/", timeout=2)          # nothing there any more
        return found, port
    found, port = go(scene())
    assert found == {"url": f"https://127.0.0.1:{port}/", "code": yuki_server["code"], "pin": yuki_server["pin"]}
    with pytest.raises(ValueError):
        yuki.public_key_of(b"not a certificate at all")


def test_yuki_is_off_until_a_parent_sets_her_up_and_never_for_kids(tmp_path, monkeypatch):
    from nokaze_tv import core as c, yuki
    core, ran = make_core(tmp_path, monkeypatch)
    dad = core.store.profile(go(core.op_save_profile({"name": "Dad"}))["id"])
    core.profile_id = dad["id"]
    assert core.state()["assistant"] is None and core.assistant() is None
    with pytest.raises(c.Refused):
        core.app("yuki")                                     # not there at all until she is set up

    seen = {"url": "https://192.168.1.20:8765/", "code": "AB12-CD34-EF56-0789", "pin": "cGlu"}

    async def look(url, timeout=8):
        assert url == seen["url"]
        return dict(seen)
    monkeypatch.setattr(yuki, "look", look)
    shown = go(core.op_yuki_look({"address": "192.168.1.20"}))
    assert shown == {"url": seen["url"], "code": seen["code"], "at_home": True}
    assert core.store.data["assistant"] is None              # looking saves nothing
    with pytest.raises(c.Refused):
        go(core.op_yuki_save({"address": "192.168.1.20", "code": "0000-0000-0000-0000"}))    # not the code that was shown
    go(core.op_yuki_save({"address": "192.168.1.20", "code": seen["code"]}))
    assert core.state()["assistant"] == {"on": True, "url": seen["url"], "code": seen["code"], "here": True}

    # She has her own button, so she is not a tile and not in the store.
    her = core.app("yuki")
    assert her["assistant"] and all(a["id"] != "yuki" for a in core.apps() + core.visible_apps())
    args = core.web_args(her, 9000)
    assert f"--ignore-certificate-errors-spki-list={seen['pin']}" in args and f"--app={seen['url']}" in args
    folder = next(a for a in args if a.startswith("--user-data-dir=")).split("=", 1)[1]
    assert folder.endswith(f"{dad['id']}-yuki")              # the setting that accepts her key reaches no other site
    netflix = core.web_args(core.app("netflix"), 9001)
    assert not any("spki" in a or "fake-ui" in a for a in netflix) and f"--user-data-dir={core.web_data / dad['id']}" in netflix

    # A kids' profile has no button, and asking anyway is refused.
    core.store.data["pin"] = store.hash_secret("1234")
    kid = core.store.profile(go(core.op_save_profile({"name": "Kai", "kid": True}))["id"])
    core.profile_id = kid["id"]
    assert core.state()["assistant"]["here"] is False
    with pytest.raises(c.Refused):
        go(core.launch("yuki"))
    with pytest.raises(c.Refused):
        go(core.op_yuki_switch({"on": False}))               # and a child can't change her settings

    core.profile_id = dad["id"]
    go(core.op_yuki_switch({"on": False}))
    assert core.assistant() is None and core.state()["assistant"]["here"] is False
    go(core.op_yuki_forget({}))
    assert core.state()["assistant"] is None


# --- Surround sound from separate speakers -------------------------------------------

from nokaze_tv import surround  # noqa: E402


def speaker(sink, role, delay=0):
    return {"sink": sink, "label": sink, "role": role, "delay_ms": delay, "volume": 1.0}


def test_surround_needs_both_front_sides_and_one_speaker_per_place():
    surround.check([speaker("tv", "front"), speaker("a", "rear_left"), speaker("b", "rear_right")])
    surround.check([speaker("a", "front_left"), speaker("b", "front_right")])
    with pytest.raises(surround.Problem):
        surround.check([speaker("a", "front_left"), speaker("b", "rear")])          # no front right
    with pytest.raises(surround.Problem):
        surround.check([speaker("tv", "front"), speaker("a", "front_left")])        # two speakers on the front left
    with pytest.raises(surround.Problem):
        surround.check([speaker("tv", "front"), speaker("tv", "rear")])             # one speaker in two places


@pytest.mark.parametrize("roles,name", [
    (["front"], "Stereo"), (["front", "rear"], "4.0"), (["front", "rear_left", "rear_right", "sub"], "4.1"),
    (["front_left", "front_right", "center", "sub", "rear"], "5.1"),
])
def test_surround_names_the_set_of_speakers(roles, name):
    assert surround.layout_name(surround.layout([speaker(str(n), r) for n, r in enumerate(roles)])) == name


def test_surround_stands_down_when_a_front_speaker_is_away_but_not_for_a_rear_one():
    plan = [speaker("tv", "front"), speaker("a", "rear_left"), speaker("b", "rear_right")]
    assert surround.ready(plan, {"tv", "a", "b"})
    assert surround.ready(plan, {"tv"})                 # the rear ones are off: the front carries on
    assert not surround.ready(plan, {"a", "b"})         # no front: sound must go back to the TV
    assert not surround.ready([], {"tv"})


def test_a_speaker_can_only_wait_so_earlier_makes_the_others_wait():
    plan = [speaker("tv", "front"), speaker("a", "rear", 80)]
    later = surround.shift(plan, "a", 20)
    assert [s["delay_ms"] for s in later] == [0, 100]
    earlier = surround.shift(plan, "a", -100)            # 20 ms before the TV: the TV waits instead
    assert [s["delay_ms"] for s in earlier] == [20, 0]
    assert [s["delay_ms"] for s in surround.shift(plan, "a", 5000)] == [0, surround.MAX_DELAY_MS]
    assert plan[1]["delay_ms"] == 80                     # the plan given in is left alone


def heard_in_a_room(tmp_path, late, loud, floor=0, hum=0, echoes=0, seed=8):
    """The timing notes as sent, and as a microphone hears them: `late` ms on, `loud` times as loud, with hiss, a mains hum and echoes."""
    import array
    import wave
    np = pytest.importorskip("numpy")
    with wave.open(str(surround.pulses(tmp_path / "notes.wav", 1, [0]))) as w:
        notes = np.array(array.array("h", w.readframes(w.getnframes())), dtype=float)
    rng = np.random.default_rng(seed)
    count = len(notes) + 72000
    room = rng.uniform(-floor, floor, count) + hum * np.sin(2 * np.pi * 60 * np.arange(count) / 48000) if floor or hum else np.zeros(count)
    for ms, gain in [(late, loud)] + [(late + rng.uniform(3, 50), loud * rng.uniform(0.2, 0.5) * rng.choice([-1, 1])) for _ in range(echoes)]:
        room[int(ms * 48):int(ms * 48) + len(notes)] += gain * notes
    return np.concatenate([notes, np.zeros(72000)]), np.round(room)


@pytest.mark.parametrize("late,loud,floor,hum,echoes", [
    (0, 0.25, 0, 0, 0), (25, 0.25, 0, 0, 0), (183, 0.25, 900, 0, 0), (240, 0.25, 2500, 0, 5), (612, 0.25, 1500, 0, 3),
    (200, 0.04, 2000, 0, 0),        # the notes are much quieter than the room
    (200, 0.025, 2000, 0, 3),       # buried, with echoes
    (150, 0.03, 300, 8000, 0),      # a loud hum from the mains
    (95, 0.0003, 4, 0, 0),          # a microphone that gives almost nothing
    (420, 0.03, 1500, 6000, 4),     # everything at once
])
def test_the_microphone_finds_how_late_a_speaker_is(tmp_path, late, loud, floor, hum, echoes):
    found = surround.arrival(*heard_in_a_room(tmp_path, late, loud, floor, hum, echoes))
    assert found and abs(found[0] - late) <= 1 and found[1] >= surround.SURE


def test_the_microphone_is_not_trusted_when_it_hears_only_the_room(tmp_path):
    np = pytest.importorskip("numpy")
    sent, _ = heard_in_a_room(tmp_path, 0, 1.0)
    rng = np.random.default_rng(5)
    count = len(sent)
    assert surround.arrival(sent, np.zeros(count)) is None                                       # unplugged or muted
    assert surround.arrival(np.zeros(count), sent) is None                                       # nothing was sent: volume at zero
    talk = rng.uniform(-400, 400, count)                                                         # someone talks: loud patches now and then
    for _ in range(9):
        start, length = int(rng.integers(0, count - 20000)), int(rng.integers(3000, 16000))
        talk[start:start + length] += rng.uniform(-6000, 6000, length)
    for room in (rng.uniform(-4000, 4000, count), rng.uniform(-500, 500, count) + 7000 * np.sin(2 * np.pi * 60 * np.arange(count) / 48000), talk):
        found = surround.arrival(sent, np.round(room))
        assert found is None or found[1] < surround.SURE * 0.75


def test_the_timing_notes_are_soft_rising_notes_not_noise(tmp_path):
    import array
    import wave
    with wave.open(str(surround.pulses(tmp_path / "notes.wav", 2, [1]))) as w:
        both = array.array("h", w.readframes(w.getnframes()))
    left, right = both[0::2], both[1::2]
    assert max(map(abs, left)) == 0 and 12000 < max(map(abs, right)) <= 20000                   # only on the speaker asked for
    first = right[int(surround.PULSES[0] * 48000):int(surround.PULSES[0] * 48000) + 6240]

    def pitch(part):                                        # from how often the wave crosses zero
        return sum(1 for a, b in zip(part, part[1:]) if a < 0 <= b) * 48000 / len(part)
    assert abs(pitch(first[:480]) - 1100) < 250 and pitch(first[3360:3840]) > pitch(first[:480]) * 1.3     # it starts near C and glides up
    assert abs(first[0]) < 50 and max(map(abs, first[:48])) < 6000 and max(map(abs, first[-96:])) < 300     # it starts and ends softly: no click
    assert len(surround.NOTES) == len(surround.PULSES)


def test_without_numpy_the_notes_are_still_found_by_their_loudness(tmp_path):
    sent, heard = heard_in_a_room(tmp_path, 183, 0.25, floor=300)
    found = surround.arrival_by_loudness([int(v) for v in sent], [int(v) for v in heard])
    assert found and abs(found[0] - 183) <= 4 and found[1] >= surround.SURE
    assert surround.arrival_by_loudness([int(v) for v in sent], [0] * len(sent)) is None


def test_delays_from_what_the_microphone_heard():
    plan = [speaker("tv", "front"), speaker("a", "rear_left"), speaker("b", "rear_right", 30)]
    new, late = surround.settle(plan, {"tv": 25, "a": 180, "b": 270})      # b was heard with its 30 ms wait in it: 240 by itself
    assert {s["sink"]: s["delay_ms"] for s in new} == {"tv": 215, "a": 60, "b": 0}     # everyone waits for b, the slowest
    assert late == 25                                   # the front is 25 ms slow by itself
    assert surround.lateness({"speakers": new, "late_ms": late}) == 240       # with its wait, sound is 240 ms behind the picture
    # nothing is claimed about the picture when no front speaker was heard
    new, late = surround.settle(plan, {"a": 100, "b": 130})                 # b is 100 by itself too: they are already together
    assert {s["sink"]: s["delay_ms"] for s in new} == {"tv": 0, "a": 0, "b": 0} and late is None
    assert surround.settle(plan, {}) == ([dict(s) for s in plan], None)


def test_until_it_is_set_lateness_goes_by_what_the_front_speaker_says():
    plan = {"late_ms": None, "speakers": [speaker("bt", "front", 40), speaker("a", "rear", 0)]}
    assert surround.lateness_now(plan, {"bt": 180, "a": 300}) == 220        # the rear one doesn't carry the voices
    assert surround.lateness_now(plan, {}) == 40
    assert surround.lateness_now({**plan, "late_ms": 10}, {"bt": 180}) == 50    # once set, that stands


def test_what_speakers_say_about_their_lateness_is_read_from_the_sound_system():
    dump = json.dumps([
        {"id": 40, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": "bluez_output.AA", "media.class": "Audio/Sink"}}},
        {"id": 41, "type": "PipeWire:Interface:Port", "info": {"props": {"node.id": 40, "port.name": "playback_FL"}, "params": {"Latency": [
            {"direction": "Input", "minQuantum": 0, "maxQuantum": 1.0, "minRate": 0, "maxRate": 4800, "minNs": 0, "maxNs": 50_000_000},
            {"direction": "Output", "maxNs": 900_000_000}]}}},
        {"id": 42, "type": "PipeWire:Interface:Port", "info": {"props": {"node.id": 40, "port.name": "monitor_FL"}, "params": {"Latency": [
            {"direction": "Input", "maxNs": 700_000_000}]}}},
    ])
    assert surround.said_late(dump) == {"bluez_output.AA": 155}              # 50 ms + 100 ms + one step of 5.3 ms
    assert surround.said_late("not json") == {}


def test_only_real_speakers_and_microphones_are_offered():
    node = lambda n, name, cls, **more: {"id": n, "info": {"props": {"node.name": name, "media.class": cls, **more}}}
    dump = json.dumps([
        node(1, surround.SINK, "Audio/Sink"), node(2, surround.INNER, "Audio/Sink"),
        node(3, "alsa_output.hdmi", "Audio/Sink", **{"node.description": "TV"}),
        node(4, "bluez_output.AA_BB.1", "Audio/Sink", **{"node.description": "Kitchen speaker", "device.api": "bluez5"}),
        node(5, "alsa_input.usb", "Audio/Source", **{"node.description": "USB microphone"}), node(6, "soiree_ear", "Audio/Source"),
        node(7, "soiree_take_1", "Stream/Input/Audio"),
    ])
    assert [(s["sink"], s["bluetooth"]) for s in surround.real_sinks(dump)] == [("alsa_output.hdmi", False), ("bluez_output.AA_BB.1", True)]
    assert [m["label"] for m in surround.microphones(dump)] == ["USB microphone"]
    assert surround.own_sink(dump)["id"] == 1 and surround.own(dump, surround.INNER)["id"] == 2


def test_each_speakers_carrier_takes_its_own_channels_and_its_delay():
    channels = ["FL", "FR", "RL", "RR"]
    rear = surround.carrier_config(2, speaker("bluez_output.AA", "rear_left", 85), channels, "effect")
    assert 'audio.position = [ RL FL FR ]' in rear and '"Delay (s)" = 0.0850' in rear
    assert 'target.object = "bluez_output.AA" audio.position = [ FL FR ]' in rear
    assert 'name = fillRL label = mixer control = { "Gain 1" = 0.6000 "Gain 2" = -0.4000 }' in rear      # the fill: mostly its own side of the front
    plain = surround.carrier_config(2, speaker("bluez_output.AA", "rear_left", 85), channels, "off")
    assert 'name = fillRL label = mixer control = { "Gain 1" = 0.0000 "Gain 2" = 0.0000 }' in plain       # a test sound stays where it is sent
    front = surround.carrier_config(1, speaker("tv", "front"), channels, "same")
    assert 'audio.position = [ FL FR ]' in front and "fill" not in front        # the front is never filled from itself
    for text in (rear, plain, front):
        assert "node.dont-fallback = true" in text and text.count("{") == text.count("}")
    # a stereo pair: left to its left speaker, right to its right one, or the other way round when they stand swapped
    assert '{ output = "sumFL:Out" input = "outL:In" }' in front and '{ output = "sumFR:Out" input = "outR:In" }' in front
    swapped = surround.carrier_config(1, {**speaker("tv", "front"), "swap": True}, channels, "same")
    assert '{ output = "sumFR:Out" input = "outL:In" }' in swapped and '{ output = "sumFL:Out" input = "outR:In" }' in swapped
    one = surround.carrier_config(2, {**speaker("a", "rear_left"), "swap": True}, channels, "off")
    assert '{ output = "sumRL:Out" input = "outL:In" }' in one and '{ output = "sumRL:Out" input = "outR:In" }' in one
    # A speaker's program only depends on where it stands. Its delay, the fill, room correction and the sound character
    # are knobs: they are turned while it plays, so the sound has no gap and its timing stays as it was measured.
    here = lambda s, mode="effect", **more: surround.carrier_parts(2, s, channels, mode, **more)
    settings, knobs = here(speaker("a", "rear_left"))
    for other, mode, more in ((speaker("a", "rear_left", 85), "effect", {}), (speaker("a", "rear_left"), "off", {}), (speaker("a", "rear_left"), "same", {}),
                              ({**speaker("a", "rear_left"), "eq": [[1000, 1.4, -4]]}, "effect", {}), (speaker("a", "rear_left"), "effect", {"tone": (4, 0, 2)}),
                              ({**speaker("a", "rear_left"), "eq": [[1000, 1.4, -4]]}, "effect", {"eq": False})):
        assert here(other, mode, **more)[0] == settings
    assert here(speaker("a", "rear_left", 85))[1] != knobs and here(speaker("a", "rear_left", 85))[1]["outL:Delay (s)"] == 0.085
    assert {k for k, v in here(speaker("a", "rear_left"), "off")[1].items() if v != knobs[k]} == {"fillRL:Gain 1", "fillRL:Gain 2", "waitRL:Delay (s)"}
    assert here(speaker("a", "rear_right"))[0] != settings and here({**speaker("a", "rear_left"), "swap": True})[0] == settings      # one channel: nothing to swap
    assert surround.carrier_parts(1, {**speaker("tv", "front"), "swap": True}, channels, "effect")[0] != surround.carrier_parts(1, speaker("tv", "front"), channels, "effect")[0]
    assert all(("name = %s " % name.split(":")[0]) in settings and ('"%s" = ' % name.split(":")[1]) in settings for name in knobs)  # every knob exists
    assert surround.with_knobs(settings, here(speaker("a", "rear_left", 85))[1]) == surround.carrier_config(2, speaker("a", "rear_left", 85), channels, "effect")
    centre = surround.carrier_parts(3, speaker("c", "center"), ["FL", "FR", "FC", "RL", "RR"], "effect")
    assert centre[1]["sumFC:Gain 2"] == 0.5 and surround.carrier_parts(3, speaker("c", "center"), ["FL", "FR", "FC", "RL", "RR"], "off")[1]["sumFC:Gain 2"] == 0.0


def test_bluetooth_speakers_are_told_apart_from_remotes():
    assert system.is_speaker("Name: JBL Flip 6\n\tIcon: audio-card\n")
    assert system.is_speaker("Name: Soundbar\n\tUUID: Audio Sink (0000110b-0000-1000-8000-00805f9b34fb)\n")
    assert not system.is_speaker("Name: Hisense Remote\n\tIcon: input-keyboard\n")


def test_surround_is_set_up_by_a_parent_one_speaker_to_a_place(tmp_path, monkeypatch):
    from nokaze_tv import core as c
    core, ran = make_core(tmp_path, monkeypatch)
    kept = []

    async def keep(plan):
        kept.append(json.loads(json.dumps(plan)))

    async def look():
        core.surround.present = [{"id": n, "sink": s, "label": s.upper(), "bluetooth": s != "tv"} for n, s in enumerate(("tv", "a", "b"))]
        return ""
    monkeypatch.setattr(core.surround, "keep", keep)
    monkeypatch.setattr(core.surround, "look", look)
    dad = go(core.op_save_profile({"name": "Dad"}))["id"]
    core.profile_id = dad
    assert core.state()["surround"]["on"] is False and core.state()["surround"]["speakers"] == []
    with pytest.raises(c.Refused):
        go(core.op_surround_switch({"on": True}))                            # nothing to switch on yet
    go(core.op_surround_place({"sink": "a", "role": "rear_left"}))
    with pytest.raises(c.Refused):
        go(core.op_surround_switch({"on": True}))                            # rear speakers alone: no front
    go(core.op_surround_place({"sink": "tv", "role": "front"}))
    go(core.op_surround_place({"sink": "b", "role": "rear_left"}))           # b takes a's place
    plan = core.store.data["surround"]
    assert [(s["sink"], s["role"], s["label"]) for s in plan["speakers"]] == [("tv", "front", "TV"), ("b", "rear_left", "B")]
    go(core.op_surround_place({"sink": "b", "role": "rear"}))                # one speaker moves, it is never in two places
    assert [(s["sink"], s["role"]) for s in plan["speakers"]] == [("tv", "front"), ("b", "rear")]
    with pytest.raises(c.Refused):
        go(core.op_surround_place({"sink": "b", "role": "ceiling"}))
    go(core.op_surround_shift({"sink": "b", "ms": -30}))                     # earlier than the TV: the TV waits
    assert [s["delay_ms"] for s in plan["speakers"]] == [30, 0]
    loud = []

    async def set_volume(sink, volume):
        loud.append((sink, volume))
    monkeypatch.setattr(core.surround, "set_volume", set_volume)
    go(core.op_surround_volume({"sink": "b", "volume": 0.62}))             # one speaker's own loudness, applied at once
    go(core.op_surround_volume({"sink": "b", "volume": 0.01}))             # never silent
    assert loud == [("b", 0.62), ("b", 0.1)] and plan["speakers"][1]["volume"] == 0.1
    with pytest.raises(c.Refused):
        go(core.op_surround_volume({"sink": "nobody", "volume": 0.5}))
    go(core.op_surround_fill({"mode": "same"}))
    go(core.op_surround_late({"by": 20}))
    assert plan["fill"] == "same" and plan["late_ms"] == 20 and core.state()["surround"]["late"] == 50
    assert kept[-1]["speakers"] == plan["speakers"]                          # every change reaches the sound system
    go(core.op_surround_place({"sink": "tv", "role": None}))
    go(core.op_surround_place({"sink": "b", "role": None}))
    assert plan["speakers"] == [] and plan["on"] is False                    # the last speaker out switches it off

    # A stereo pair, two speakers that connect as one: it is the whole front by itself, standing left and right.
    go(core.op_surround_place({"sink": "a", "role": "front", "pair": True}))
    assert [(s["sink"], s["role"], s["pair"], s["swap"]) for s in plan["speakers"]] == [("a", "front", True, False)]
    core.surround.active = True                                              # as the sound system would report once it plays
    go(core.op_surround_switch({"on": True}))                                # a pair alone is a full front
    go(core.op_surround_swap({"sink": "a"}))
    assert plan["speakers"][0]["swap"] is True
    sounds = []

    async def sound(kind, channels, sounding, target=None):
        sounds.append((sounding, target))
    monkeypatch.setattr(core.surround, "sound", sound)
    go(core.op_surround_sound({"what": "find", "sink": "a", "side": "left"}))
    go(core.op_surround_sound({"what": "find", "sink": "a"}))
    assert sounds == [(["FR"], "a"), (["FL", "FR"], "a")]                    # swapped: its left speaker is the one wired as right
    sounds.clear()
    # A subwoofer wired to the pair: its channel is sent to the pair. One of its own replaces that, and the other way round.
    with pytest.raises(c.Refused):
        go(core.op_surround_sub_through({"sink": "b"}))                      # b has no place yet
    go(core.op_surround_sub_through({"sink": "a"}))
    assert plan["speakers"][0]["sub"] is True and core.state()["surround"]["shape"] == "2.1"
    go(core.op_surround_sound({"what": "find", "sink": "a", "low": True}))
    go(core.op_surround_place({"sink": "b", "role": "sub"}))
    assert [(s["sink"], s["role"], bool(s.get("sub"))) for s in plan["speakers"]] == [("a", "front", False), ("b", "sub", False)]
    go(core.op_surround_sub_through({"sink": "a"}))
    assert [(s["sink"], s["role"], s["sub"]) for s in plan["speakers"]] == [("a", "front", True)]
    go(core.op_surround_sub_through({"sink": None}))
    assert plan["speakers"][0]["sub"] is False and core.state()["surround"]["shape"] == "Stereo"
    go(core.op_surround_place({"sink": "b", "role": "front_left"}))          # a single speaker on the front left replaces the pair
    assert [(s["sink"], s["role"], s["pair"]) for s in plan["speakers"]] == [("b", "front_left", False)]
    go(core.op_surround_place({"sink": "b", "role": "rear_left", "pair": True}))
    assert plan["speakers"][0]["pair"] is False                              # one side only: never a pair
    with pytest.raises(c.Refused):
        go(core.op_surround_swap({"sink": "b"}))
    go(core.op_surround_place({"sink": "b", "role": None}))

    core.store.data["pin"] = store.hash_secret("1234")
    kid = core.store.profile(go(core.op_save_profile({"name": "Kid", "kid": True}))["id"])
    core.profile_id = kid["id"]
    for op, a in (("surround_place", {"sink": "tv", "role": "front"}), ("surround_switch", {"on": True}), ("surround_measure", {"source": "x"}),
                  ("pair_speaker", {"mac": "AA:BB:CC:DD:EE:FF"}), ("surround_sound", {"what": "all"})):
        with pytest.raises(c.Refused):
            go(getattr(core, "op_" + op)(a))


def test_the_sound_systems_state_is_read_even_when_it_changed_halfway():
    node = lambda n, name: {"id": n, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": name, "media.class": "Audio/Sink"}}}
    first, second = [node(3, "tv"), node(4, "old"), node(5, "bluez_output.A")], [{"id": 4, "info": None}, node(6, "bluez_output.B")]
    dump = json.dumps(first) + "\n" + json.dumps(second) + "\n"
    assert {s["sink"] for s in surround.real_sinks(dump)} == {"bluez_output.A", "bluez_output.B", "tv"}        # "old" went away, B came
    assert {s["sink"] for s in surround.real_sinks(json.dumps(first))} == {"bluez_output.A", "old", "tv"}
    assert surround.things("") is None and surround.things("[{") is None and surround.things("[]") == []
    assert [o["id"] for o in surround.things(json.dumps(first) + "\n[{")] == [3, 4, 5]          # a cut-off second list: the first still counts


def test_surround_is_not_taken_down_by_one_unreadable_look(tmp_path):
    calls = []

    async def run(*command, timeout=None):
        calls.append(command)
        return (0, "[{ cut off") if command[0] == "pw-dump" else (0, "")
    box = surround.Surround(run, tmp_path)
    box.active, box.present = True, [{"id": 3, "sink": "tv", "label": "TV", "bluetooth": False}]
    go(box.keep({"on": True, "speakers": [speaker("tv", "front")]}))
    assert box.active and box.present and {c[0] for c in calls} == {"pw-dump"}      # it looked three times and touched nothing
    assert len(calls) == 3


def test_a_subwoofer_plugged_into_another_speaker_rides_on_it():
    pair = {**speaker("tuk", "front"), "pair": True, "sub": True}
    plan = [pair, speaker("a", "rear_left"), speaker("b", "rear_right")]
    surround.check(plan)
    channels = surround.layout(plan)
    assert channels == ["FL", "FR", "LFE", "RL", "RR"] and surround.layout_name(channels) == "4.1"
    text = surround.carrier_config(1, pair, channels, "effect")
    assert "audio.position = [ FL FR LFE ]" in text                          # it also takes the subwoofer's channel
    assert '{ output = "inLFE:Out" input = "sumFL:In 2" }' in text and '{ output = "inLFE:Out" input = "sumFR:In 2" }' in text
    assert "bq_lowpass" not in text                                          # no bass made up from stereo: the speaker's own sub output does that
    rear = surround.carrier_config(2, plan[1], channels, "effect")
    assert "LFE" not in rear
    with pytest.raises(surround.Problem):
        surround.check(plan + [speaker("boom", "sub")])                      # not two subwoofers
    with pytest.raises(surround.Problem):
        surround.check([pair, {**speaker("a", "rear"), "sub": True}])
    assert not surround.carries_sub({**speaker("boom", "sub"), "sub": True})   # a subwoofer of its own is just that
    assert surround.layout([speaker("tuk", "front")]) == ["FL", "FR"]


def test_test_sounds_say_in_their_own_head_which_channel_is_which(tmp_path):
    import struct
    path = surround.named(surround.click_track(tmp_path / "c.wav", 5, [2], seconds=1), ["FL", "FR", "LFE", "RL", "RR"])
    raw = path.read_bytes()
    kind, count, rate = struct.unpack_from("<HHI", raw, 20)
    mask, = struct.unpack_from("<I", raw, 40)
    assert raw[:4] == b"RIFF" and raw[8:16] == b"WAVEfmt " and (kind, count, rate) == (0xFFFE, 5, 48000)
    assert mask == 0x1 | 0x2 | 0x8 | 0x10 | 0x20                       # front left, front right, subwoofer, rear left, rear right
    assert struct.unpack_from("<I", raw, 4)[0] == len(raw) - 8 and raw[60:64] == b"data" and len(raw) - 68 == 48000 * 5 * 2


def test_only_an_apps_sound_counts_as_playing():
    node = lambda n, name, cls, state: {"id": n, "info": {"state": state, "props": {"node.name": name, "media.class": cls}}}
    ours = [node(1, "soiree_give_1", "Stream/Output/Audio", "running"), node(2, surround.DOOR, "Stream/Output/Audio", "running"),
            node(3, "tv", "Audio/Sink", "running")]
    assert not surround.playing(json.dumps(ours))
    assert not surround.playing(json.dumps(ours + [node(4, "Google Chrome", "Stream/Output/Audio", "idle")]))       # paused
    assert surround.playing(json.dumps(ours + [node(4, "Google Chrome", "Stream/Output/Audio", "running")]))
    assert not surround.playing("") and not surround.playing("[{")


def test_a_fresh_measurement_only_moves_speakers_when_it_can_be_heard():
    old = [speaker("tv", "front", 215), speaker("a", "rear_left", 60), speaker("b", "rear_right", 0)]
    assert surround.moved(old, [speaker("tv", "front", 218), speaker("a", "rear_left", 57), speaker("b", "rear_right", 0)]) == {}
    assert surround.moved(old, [speaker("tv", "front", 215), speaker("a", "rear_left", 95), speaker("b", "rear_right", 2)]) == {"a": 35, "b": 2}


def test_a_microphone_by_the_tv_is_worked_out_for_the_seat():
    plan = [speaker("tv", "front"), speaker("c", "center"), speaker("a", "rear_left"), speaker("b", "rear_right")]
    heard = {"tv": 20, "c": 21, "a": 200, "b": 260}
    assert surround.at_seat(heard, plan, None) == heard and surround.at_seat(heard, plan, {"where": "seat", "distance_m": 3}) == heard
    # 3.43 m is 10 ms of sound: by the TV the front is heard 10 ms too early and the rear 10 ms too late
    assert surround.at_seat(heard, plan, {"where": "front", "distance_m": 3.43}) == {"tv": 30, "c": 31, "a": 190, "b": 250}
    assert surround.seat_ms({"where": "front", "distance_m": 99}) == 12 * surround.MS_PER_METRE         # a room, not a hall
    assert round(surround.seat_ms({"where": "front"}), 1) == 7.3                                        # 2.5 m when not said


def test_the_keeper_moves_a_speaker_only_when_two_looks_agree_and_checks_afterwards():
    from nokaze_tv import live
    k = live.Keeper()
    look = lambda **rear: {"front": 300.0, **{name: (ms, 80.0) for name, ms in rear.items()}}
    assert k.step(look(rear_left=0.4, rear_right=-3.0)) == [] and k.said == {"found": "in_time"}
    assert k.step(look(rear_left=35.2, rear_right=0.0)) == []               # once is not enough
    assert k.step(look(rear_left=12.0, rear_right=0.0)) == []               # and the second look must agree with the first
    assert k.step(look(rear_left=12.6, rear_right=0.0)) == [("rear_left", -13)]
    assert k.said == {"found": "trying", "name": "rear_left", "ms": 13}
    assert k.step(look(rear_left=12.6, rear_right=40.0)) == [("rear_left", 13)]     # it did not turn up where it belongs: undo
    assert k.said == {"found": "undone", "name": "rear_left"} and k.avoid == {"rear_left": [13.0]}
    assert k.step(look(rear_right=40.0)) == [] and k.step(look(rear_right=40.8)) == [("rear_right", -41)]
    assert k.step({}) == []                                                 # nothing could be made out: wait, judge nothing
    assert k.step(look(rear_right=0.6)) == [] and k.said == {"found": "moved", "name": "rear_right", "ms": 41}
    assert k.step(look(rear_left=5.0, rear_right=-7.9)) == []               # less than can be heard: left alone

    by_tv = live.Keeper()                                                   # the microphone by the TV: a rear in time shows up 20 ms late there
    assert by_tv.step(look(rear_left=20.5), target=20) == [] and by_tv.said == {"found": "in_time"}
    assert by_tv.step(look(rear_left=50.0), target=20) == [] and by_tv.step(look(rear_left=50.4), target=20) == [("rear_left", -30)]


def test_the_rear_speakers_are_read_out_of_ordinary_stereo_sound():
    np = pytest.importorskip("numpy")
    from nokaze_tv import live
    rate = live.RATE
    rng, walls = np.random.default_rng(4), np.random.default_rng(9)
    count = 12 * rate

    def tone(low, high):
        spectrum = np.fft.rfft(rng.standard_normal(count))
        freq = np.fft.rfftfreq(count, 1 / rate)
        spectrum[(freq < low) | (freq > high)] = 0
        return np.fft.irfft(spectrum, count)

    def late(sound, ms, loud=1.0):
        shift = int(round(ms * rate / 1000))
        return np.concatenate([np.zeros(shift), sound[:count - shift]]) * loud

    def in_room(sound):                                     # five echoes off the walls, some upside down
        return sound + sum(late(sound, walls.uniform(2, 45), walls.uniform(0.15, 0.45) * walls.choice([-1, 1])) for _ in range(5))

    voice = tone(200, 3500) * (0.5 + 0.5 * np.sin(2 * np.pi * 3.7 * np.arange(count) / rate)) ** 2
    left, right = voice + 0.35 * tone(80, 9000), voice + 0.35 * tone(80, 9000)      # a voice in the middle, some sound to each side

    def room(rear_left=0.0, rear_right=0.0, sound=(left, right)):
        a, b = sound                                        # the front plays at 240 ms; the rears are fed 12 ms later on purpose
        mic = in_room(late(a, 240)) + in_room(late(b, 240.3, 0.9))
        mic = mic + in_room(late(0.6 * a - 0.4 * b, 252 + rear_left, 0.5)) + in_room(late(0.6 * b - 0.4 * a, 252 + rear_right, 0.5))
        return a, b, mic + 0.02 * rng.standard_normal(count)

    got = live.measure(*room(rear_left=35.0, rear_right=-0.6), 12.0)
    assert got["front"] > live.SURE and abs(got["rear_left"][0] - 35.0) < 0.5 and abs(got["rear_right"][0] + 0.6) < 0.5
    got = live.measure(*room(rear_left=-80.0, rear_right=20.4), 12.0)
    assert abs(got["rear_left"][0] + 80.0) < 0.5 and abs(got["rear_right"][0] - 20.4) < 0.5
    assert abs(live.measure(*(-v for v in room(rear_left=35.0, rear_right=-0.6)), 12.0)["rear_left"][0] - 35.0) < 0.5     # a microphone wired upside down
    mono = live.measure(*room(rear_left=35.0, sound=(voice, voice)), 12.0)
    assert "rear_left" not in mono and "rear_right" not in mono                 # one voice in the middle: nothing can be told, and nothing is
    assert live.measure(left * 0, right * 0, left, 12.0) == {} and live.measure(left[:1000], right[:1000], left[:1000], 12.0) == {}


def test_keeping_in_time_while_playing_listens_and_moves_a_drifted_speaker(tmp_path, monkeypatch):
    from nokaze_tv import core as c
    core, ran = make_core(tmp_path, monkeypatch)
    core.profile_id = go(core.op_save_profile({"name": "Dad"}))["id"]
    plan = core.surround_plan()
    plan.update(on=True, fill="effect", speakers=[speaker("tv", "front", 215), speaker("a", "rear_left", 60), speaker("b", "rear_right", 0)])
    box = core.surround
    box.active, box.present, box.mics = True, [{"id": n, "sink": s} for n, s in enumerate(("tv", "a", "b"))], []
    state = {"playing": True, "looks": 0, "rear_left": 0.0}

    async def look():
        return "[]"

    async def mic_port(source):
        return source + ":capture_FL"

    async def listen(port):
        state["looks"] += 1
        return [0.0], [0.0], [0.0]

    async def keep(plan):
        pass
    for name, thing in (("look", look), ("mic_port", mic_port), ("listen", listen), ("keep", keep)):
        monkeypatch.setattr(box, name, thing)
    monkeypatch.setattr(c.surround, "playing", lambda dump: state["playing"])
    monkeypatch.setattr(c.live, "measure", lambda left, right, mic, fill, rate, avoid: {
        "front": 300.0, "rear_left": (state["rear_left"], 90.0), "rear_right": (state.get("rear_right", 0.3), 90.0)})
    clock = [1000.0]
    monkeypatch.setattr(c.time, "monotonic", lambda: clock[0])

    def later(seconds=31):
        clock[0] += seconds
        go(core.watch_timing(plan))

    later()
    assert state["looks"] == 0                                                   # off: it never listens
    with pytest.raises(c.Refused):
        go(core.op_surround_watch({"on": True}))                                 # no microphone plugged in
    box.mics = [{"id": 9, "source": "usb", "label": "USB microphone"}]
    go(core.op_surround_watch({"on": True}))
    later(1); later(1)
    assert state["looks"] == 0                                                   # a moment after switching on
    state["playing"] = False
    later()
    assert state["looks"] == 0                                                   # nothing is playing: nothing to listen to, and it plays nothing itself
    assert not any(cmd[0] == "pw-cat" for cmd in ran)
    state["playing"] = True
    later()
    assert state["looks"] == 1 and core.watch_last["found"] == "in_time"
    later(5)
    assert state["looks"] == 1                                                   # half a minute between looks
    state["rear_left"] = 34.6                                                    # the rear left speaker reconnected and now plays later
    later()
    assert plan["speakers"][1]["delay_ms"] == 60                                 # one look is not enough
    later()
    assert [s["delay_ms"] for s in plan["speakers"]] == [215, 25, 0]             # two agreed: it is moved 35 ms earlier
    state["rear_left"] = -0.4
    later()
    assert core.watch_last["found"] == "moved" and core.watch_last["label"] == "a" and core.watch_last["ms"] == 35
    plan["mic"] = {"where": "front", "distance_m": 3.43}                         # by the TV a rear in time shows up 20 ms late
    state["rear_left"], state["rear_right"] = 20.2, 19.6
    later(); later()
    assert [s["delay_ms"] for s in plan["speakers"]] == [215, 25, 0] and core.watch_last["found"] == "in_time"
    plan["fill"] = "same"
    later()
    assert core.watch_last["found"] == "needs_effect"
    plan["fill"] = "effect"
    box.mics = []
    later()
    assert core.watch_last["found"] == "no_mic"
    go(core.op_surround_watch({"on": False}))
    looks = state["looks"]
    later()
    assert state["looks"] == looks and core.state()["surround"]["watch"]["on"] is False
    go(core.op_surround_mic_place({"where": "front", "distance_m": 40}))
    assert plan["mic"] == {"where": "front", "distance_m": 12.0} and core.state()["surround"]["mic"]["where"] == "front"


# --- Loudness and room correction --------------------------------------------------

def coloured_speaker(tmp_path, filters, loud=1.0, late=120, echoes=5, seed=3, no_bass_below=None):
    """The sweep as sent, and as a microphone hears it from a speaker with this colour in a room with echoes."""
    np = pytest.importorskip("numpy")
    from nokaze_tv import tone
    rate = tone.RATE
    sweep = np.array([tone.sweep_value(i) for i in range(int(rate * (tone.SWEEP_SECONDS + 0.2)))])
    spectrum, freq = np.fft.rfft(sweep), np.fft.rfftfreq(len(sweep), 1 / rate)
    db = np.zeros(len(freq))
    for pitch, sharp, gain in filters:
        db += np.array([tone.peaking_db(pitch, sharp, gain, max(1.0, f)) for f in freq[::64]]).repeat(64)[:len(freq)]
    if no_bass_below:
        db += np.where(freq < no_bass_below, 24 * np.log2(np.maximum(freq, 1) / no_bass_below), 0)
    played = np.fft.irfft(spectrum * 10 ** (db / 20), len(sweep)) * loud
    rng = np.random.default_rng(seed)
    room = 30.0 * rng.standard_normal(len(sweep) + 72000)
    for ms, gain in [(late, 1.0)] + [(late + rng.uniform(3, 60), rng.uniform(0.15, 0.4) * rng.choice([-1, 1])) for _ in range(echoes)]:
        room[int(ms * rate / 1000):int(ms * rate / 1000) + len(played)] += gain * played
    return np.concatenate([sweep, np.zeros(72000)]), room


def test_room_correction_turns_down_what_booms_and_matches_the_other_speakers_to_the_front(tmp_path):
    import math
    from nokaze_tv import tone
    front = tone.response(*coloured_speaker(tmp_path, [(80, 3, 9), (160, 4, 6)], loud=0.5))                 # a fair speaker, a room that booms
    small = tone.response(*coloured_speaker(tmp_path, [(1000, 1.4, 7), (4000, 1.4, -6)], loud=0.2, late=260, no_bass_below=150))
    assert abs(front["late_ms"] - 120) <= 1 and abs(small["late_ms"] - 260) <= 1
    assert abs((front["level"] - small["level"]) - 20 * math.log10(0.5 / 0.2)) < 4          # it hears which is louder, roughly by how much

    def around(curve, low, high):
        middle = sorted(v for c, v in zip(tone.BANDS, curve) if 300 <= c <= 3000)
        return [v - middle[len(middle) // 2] for c, v in zip(tone.BANDS, curve) if low <= c <= high]

    own, like = tone.design(front["bands"]), tone.design(small["bands"], front["bands"])
    assert own and all(pitch <= 250 and gain < 0 for pitch, _, gain in own)                 # the front: only booming low notes, only down
    assert 1 <= len(like) <= tone.MOST_FILTERS and all(tone.DEEPEST <= g <= tone.HIGHEST for _, _, g in like)
    assert any(790 <= pitch <= 1270 and gain <= -3 for pitch, _, gain in like)              # the honk around 1 kHz comes down
    assert not any(pitch < 140 and gain > 0 for pitch, _, gain in like)                     # no bass is asked of a speaker that has none
    before = max(abs(a - b) for a, b in zip(around(small["bands"], 200, 8000), around(front["bands"], 200, 8000)))
    now = max(abs(a - b) for a, b in zip(around(tone.after(small["bands"], like), 200, 8000), around(tone.after(front["bands"], own), 200, 8000)))
    assert before > 6 and now < 4                                                            # it sounds much more like the front one
    assert tone.design(front["bands"], front["bands"]) == own                                # matched to itself: only the booming notes again
    assert tone.response([0.0] * 1000, [0.0] * 1000) is None


def test_speakers_are_made_equally_loud_by_turning_the_louder_ones_down():
    from nokaze_tv import tone
    settings, quiet = tone.volumes({"tv": -4.0, "a": -10.0, "b": -10.0})
    assert settings == {"tv": 0.79, "a": 1.0, "b": 1.0} and quiet == []                      # 6 dB is half as loud; the volume scale is cubic
    settings, quiet = tone.volumes({"tv": -4.0, "a": -6.0, "b": -40.0})                      # one is far too quiet to be matched
    assert quiet == ["b"] and settings == {"tv": 0.58, "a": 0.63, "b": 1.0}                 # the middle one comes down by 12 dB at most, not by 34
    assert tone.volumes({}) == ({}, [])
    plan = [speaker("tv", "front"), speaker("a", "rear_left"), speaker("boom", "sub")]
    flat = [0.0] * len(tone.BANDS)
    honky = [8.0 if 790 <= c <= 1270 else 0.0 for c in tone.BANDS]
    tuned, quiet = tone.tune(plan, {"tv": flat, "a": honky, "boom": flat}, {"tv": 0.0, "a": -6.0, "boom": -30.0})
    by = {s["sink"]: s for s in tuned}
    assert by["tv"]["eq"] == [] and by["a"]["eq"] and "eq" not in by["boom"] and by["boom"]["volume"] == 1.0    # a subwoofer is left as it is
    assert by["a"]["volume"] == 1.0 and 0.55 < by["tv"]["volume"] < 0.8 and quiet == []         # the honk it loses makes "a" quieter still
    kept, _ = tone.tune(plan, {"tv": flat, "a": honky}, {"tv": 0.0, "a": -6.0}, set_loudness=False)
    assert [s["volume"] for s in kept] == [1.0, 1.0, 1.0]                                    # with the microphone by the TV, loudness is left alone
    assert plan[1].get("eq") is None                                                         # the plan given in is not touched


def test_a_speakers_filters_sit_in_its_carrier_and_can_be_left_out():
    channels = ["FL", "FR", "RL", "RR"]
    rear = {**speaker("a", "rear_left", 40), "eq": [[1007.9, 1.4, -4.4], [4031.7, 1.4, 3.0]]}
    text = surround.carrier_config(2, rear, channels, "effect")
    assert text.count('"Freq" = 1007.9000 "Q" = 1.4000 "Gain" = -4.4000') == 2 and text.count("name = eq") == 12   # both filters, on both sides; room for six
    assert 'name = roomL label = mixer control = { "Gain 1" = 0.7079 }' in text                               # 3 dB quieter first, so the lift can't clip
    assert '{ output = "outL:Out" input = "roomL:In 1" }' in text and '{ output = "roomL:Out" input = "eqL0:In" }' in text
    assert '{ output = "eqL5:Out" input = "toneL:In 1" }' in text and text.count("{") == text.count("}")      # then the sound character
    plain = surround.carrier_config(2, rear, channels, "effect", eq=False)
    assert plain.count('"Freq" = 1000.0000 "Q" = 1.0000 "Gain" = 0.0000') == 12 and 'name = roomL label = mixer control = { "Gain 1" = 1.0000 }' in plain                       # while it is measured, and when correction is off
    assert plain == surround.carrier_config(2, speaker("a", "rear_left", 40), channels, "effect")
    wild = surround.carrier_config(2, {**rear, "eq": [[5, 99, 40]]}, channels, "off")
    assert '"Freq" = 20.0000 "Q" = 10.0000 "Gain" = 6.0000' in wild                                                   # nothing outside sane bounds reaches the speaker


def test_bluetooth_speakers_with_a_place_are_called_until_they_join(tmp_path, monkeypatch):
    from nokaze_tv import core as c
    assert surround.bluetooth_address("bluez_output.AA_BB_CC_11_22_33.1") == "AA:BB:CC:11:22:33"
    assert surround.bluetooth_address("alsa_output.pci-0000_00_1f.3.hdmi-stereo") is None
    core, ran = make_core(tmp_path, monkeypatch)
    plan = core.surround_plan()
    plan.update(on=True, speakers=[speaker("alsa_output.hdmi", "front"), speaker("bluez_output.AA_BB_CC_11_22_33.1", "rear_left"),
                                   speaker("bluez_output.DD_EE_FF_44_55_66.1", "rear_right")])
    core.surround.present = [{"id": 1, "sink": "alsa_output.hdmi"}, {"id": 2, "sink": "bluez_output.DD_EE_FF_44_55_66.1"}]
    clock = [500.0]
    monkeypatch.setattr(c.time, "monotonic", lambda: clock[0])

    def calls():
        async def settle():
            await asyncio.sleep(0)
        go(settle())
        return [cmd for cmd in ran if cmd.startswith("bluetoothctl connect")]

    async def once():
        core.call_speakers(plan)
        await asyncio.sleep(0)
    go(once())
    assert calls() == ["bluetoothctl connect AA:BB:CC:11:22:33"]                             # only the one that is missing
    clock[0] += 10
    go(once())
    assert len(calls()) == 1                                                                 # not again right away
    clock[0] += 15
    go(once())
    assert len(calls()) == 2
    clock[0] += 25                                                                           # the waits grow: 20 s, 30 s, 45 s ... two minutes at most
    go(once())
    assert len(calls()) == 2
    core.surround.present.append({"id": 3, "sink": "bluez_output.AA_BB_CC_11_22_33.1"})
    clock[0] += 500
    go(once())
    assert len(calls()) == 2 and not core.calling                                            # it joined: it is left in peace
    core.surround.present.pop()
    plan["on"] = False
    go(once())
    assert len(calls()) == 2                                                                 # surround is off: nobody is called


def test_a_bluetooth_speakers_own_microphone_is_not_offered():
    node = lambda n, name, **more: {"id": n, "info": {"props": {"node.name": name, "media.class": "Audio/Source", **more}}}
    dump = json.dumps([node(1, "alsa_input.usb-mic", **{"node.description": "USB microphone"}), node(2, "bluez_input.AA_BB.0", **{"node.description": "JBL"}),
                       node(3, "speakerphone", **{"device.api": "bluez5"})])
    assert [m["source"] for m in surround.microphones(dump)] == ["alsa_input.usb-mic"]


def test_steady_room_noise_and_someone_talking_are_told_apart(tmp_path):
    np = pytest.importorskip("numpy")
    from nokaze_tv import tone
    rate = tone.RATE
    rng = np.random.default_rng(12)

    def hum_and_hiss(count, loud):                          # a fan: always there, always the same
        return loud * rng.standard_normal(count) + 3 * loud * np.sin(2 * np.pi * 120 * np.arange(count) / rate)

    def talking(count, loud, share=0.45):                   # a voice across the room: comes and goes
        spectrum, freq = np.fft.rfft(rng.standard_normal(count)), np.fft.rfftfreq(count, 1 / rate)
        spectrum[(freq < 200) | (freq > 3500)] = 0
        voice = np.fft.irfft(spectrum, count)
        voice *= loud / np.sqrt(np.mean(voice ** 2))
        words = (rng.random(count // 9600 + 1) < share).repeat(9600)[:count]       # words of a fifth of a second
        return voice * words

    sent, heard = coloured_speaker(tmp_path, [(1000, 1.4, 6)], loud=0.25)
    sent, heard = sent / 32768, heard / 32768               # as the recorder gives them: 1.0 is full scale
    own = float(np.sqrt(np.mean(heard[int(0.2 * rate):int(2.8 * rate)] ** 2)))     # how loud the speaker is at the microphone

    for fan in (own / 300, own / 30):                       # a quiet room, and one with a loud fan
        quiet = tone.quiet_room(hum_and_hiss(2 * rate, fan))
        calm = tone.response(sent, heard + hum_and_hiss(len(heard), fan), quiet=quiet)
        assert calm["other"] <= 0.08                        # steady noise, however loud, is not "someone talking"
        spoken = tone.response(sent, heard + hum_and_hiss(len(heard), fan) + talking(len(heard), own / 2), quiet=quiet)
        assert spoken["other"] > tone.TOO_MUCH              # a voice half as loud as the speaker: that sweep is thrown away
        faint = tone.response(sent, heard + hum_and_hiss(len(heard), fan) + talking(len(heard), own / 40), quiet=quiet)
        assert faint["other"] <= tone.TOO_MUCH              # a murmur far below the speaker changes nothing worth a repeat

    # A word spoken while the room itself is listened to doesn't pass for the room's steady noise.
    fan = own / 300
    alone, with_word = tone.quiet_room(hum_and_hiss(2 * rate, fan)), tone.quiet_room(hum_and_hiss(2 * rate, fan) + talking(2 * rate, own / 2, share=0.3))
    assert with_word["rms"] < alone["rms"] * 2.5

    # Where the fan is louder than the speaker, the speaker isn't judged: the 120 Hz hum covers the low notes.
    loud_fan = tone.quiet_room(hum_and_hiss(2 * rate, own / 2))
    masked = tone.response(sent, heard + hum_and_hiss(len(heard), own / 2), quiet=loud_fan)
    at_120 = tone.BANDS.index(min(tone.BANDS, key=lambda b: abs(b - 120)))
    clear = tone.response(sent, heard + hum_and_hiss(len(heard), own / 300), quiet=tone.quiet_room(hum_and_hiss(2 * rate, own / 300)))
    assert at_120 in masked["unsure"] and at_120 not in clear["unsure"]
    assert not any(abs(f[0] - tone.BANDS[at_120]) < 1 for f in tone.design(masked["bands"], skip=masked["unsure"]))
    assert tone.quiet_room([0.0] * 100) is None


def test_the_sound_character_sits_in_every_carrier_and_stays_within_bounds(tmp_path):
    channels = ["FL", "FR", "RL", "RR"]
    rear = speaker("a", "rear_left", 40)
    plain = surround.carrier_config(2, rear, channels, "effect")
    assert 'name = toneLbass label = bq_lowshelf control = { "Freq" = 120.0 "Q" = 0.70 "Gain" = 0.0000 }' in plain   # always there, at nothing
    assert 'name = toneL label = mixer control = { "Gain 1" = 1.0000 }' in plain
    assert 'outputs = [ "toneLtreble:Out" "toneRtreble:Out" ]' in plain and plain.count("{") == plain.count("}")
    cinema = surround.carrier_config(2, rear, channels, "effect", tone=surround.character({"character": "cinema"}))
    assert '"Gain" = 4.0000' in cinema and 'name = toneRtreble label = bq_highshelf control = { "Freq" = 7000.0 "Q" = 0.70 "Gain" = 2.0000 }' in cinema
    assert 'name = toneL label = mixer control = { "Gain 1" = 0.6310 }' in cinema               # 4 dB quieter first: the lift can't push past full scale
    night = dict(surround.tone_controls(surround.character({"character": "night"})))
    assert night["toneL:Gain 1"] == 0.7943 and night["toneRbass:Gain"] == -6.0                   # only the lift counts for that, not the cut
    assert surround.character(None) == (0, 0, 0) and surround.character({"character": "nonsense"}) == (0, 0, 0)
    assert surround.character({"character": "custom", "custom": [40, -2.4, "x"]}) == (0, 0, 0)  # rubbish is nothing at all
    assert surround.character({"character": "custom", "custom": [40, -2.4]}) == (6, -2, 0)      # never more than 6 dB
    assert surround.character({"character": "warm", "custom": [5, 5, 5]}) == (3, 0, -2)          # their own is kept but not used
    assert all(max(abs(v) for v in c[2]) <= surround.MOST_TONE for c in surround.CHARACTERS.values())
    assert list(surround.CHARACTERS)[0] == "natural" and surround.CHARACTERS["natural"][2] == (0, 0, 0)

    # Changing it while playing: the running carrier is told, by the names the settings use.
    said, taken, answer = [], {}, ["Object: size 344, type Spa:Pod:Object:Param:Props"]

    def node(values):
        listed = [v for pair in values.items() for v in pair]
        return json.dumps([{"id": 71, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": "soiree_take_2", "media.class": "Stream/Input/Audio"},
                            "params": {"Props": [{"volume": 1.0, "params": ["channelmix.disable", False]}, {"params": listed}]}}}])

    async def run(*command, timeout=None):
        if command[0] == "pw-dump":
            return 0, node(taken)
        said.append(command)
        if "size 344" in answer[0]:
            words = command[4].replace("{ params = [ ", "").replace(" ]", "").replace(" }", "").split('" ')
            names, values = [w.strip('"') for w in words[:-1]], [w.split(' "')[0] for w in words[1:]]
            taken.update({n: float(v) for n, v in zip([names[0]] + [w.split(' "')[1] for w in words[1:-1]], values)})
        return 0, answer[0]
    box = surround.Surround(run, tmp_path)
    dump = node({})
    assert go(box.turn(dump, 2, dict(surround.tone_controls((4, 0, 2))))) is True
    assert said[-1][:4] == ("pw-cli", "set-param", "71", "Props")
    assert '"toneLbass:Gain" 4.0' in said[-1][4] and '"toneR:Gain 1" 0.631' in said[-1][4] and '"toneRtreble:Gain" 2.0' in said[-1][4]
    assert taken["toneLbass:Gain"] == 4.0 and taken["toneR:Gain 1"] == 0.631 and surround.knob_values(node(taken), "soiree_take_2") == taken
    # Many knobs go in several short commands: one long command is silently not taken in at all.
    said.clear()
    everything = surround.carrier_parts(2, {**rear, "eq": [[1007.9, 1.4, -4.4]]}, channels, "off", tone=(1, 2, 3))[1]
    assert len(everything) > 40 and go(box.turn(dump, 2, everything)) is True
    assert len(said) == -(-len(everything) // surround.KNOBS_AT_ONCE) and all(c[4].count('" ') <= surround.KNOBS_AT_ONCE for c in said)
    assert all(abs(taken[k] - v) < 1e-6 for k, v in everything.items())
    # It reads them back. What didn't take, or a command that took nothing in, means: start that speaker again.
    taken["eqL0:Gain"] = 0.0
    real_update, taken_before = dict.update, dict(taken)

    class Stuck(dict):
        def update(self, *a, **k):
            pass
    stuck = Stuck(taken)
    taken = stuck
    assert go(box.turn(dump, 2, {"eqL0:Gain": -4.4})) is False
    taken = taken_before
    answer[0] = "Object: size 8, type Spa:Pod:Object:Param:Props (262146)"
    assert go(box.turn(dump, 2, {"toneLbass:Gain": 2.0})) is False
    answer[0] = 'Error: "set-param: unknown global \'71\'"'
    assert go(box.turn(dump, 2, {"toneLbass:Gain": 2.0})) is False
    answer[0] = "Object: size 344, type Spa:Pod:Object:Param:Props"
    assert all(('name = %s ' % name.split(":")[0]) in plain for name, _ in surround.tone_controls((1, 2, 3)))    # every name exists in a carrier
    assert go(box.turn(dump, 5, dict(surround.tone_controls((4, 0, 2))))) is False                                           # no such carrier: it is started again instead


def test_the_music_for_hearing_a_character_has_lows_voices_and_highs(tmp_path):
    np = pytest.importorskip("numpy")
    import wave
    path = surround.music(tmp_path / "m.wav")
    with wave.open(str(path)) as w:
        assert (w.getnchannels(), w.getframerate()) == (2, 48000) and w.getnframes() == 480000            # ten seconds, so it loops on the beat
        both = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").reshape(-1, 2).astype(float)
    assert 0.45 * 32767 < np.abs(both).max() <= 0.5 * 32767 + 1                                           # room for a lift of 6 dB
    power, freq = np.abs(np.fft.rfft(both[:, 0])) ** 2, np.fft.rfftfreq(len(both), 1 / 48000)
    share = lambda low, high: power[(freq >= low) & (freq < high)].sum() / power.sum()
    assert share(30, 150) > 0.2 and share(150, 1500) > 0.1 and share(5000, 20000) > 0.0005                # each control has something to change
    assert abs(both[:, 0] - both[:, 1]).mean() > 50                                                       # really stereo
    assert surround.music(tmp_path / "m.wav") == path


def test_each_profile_keeps_its_own_sound_character(tmp_path, monkeypatch):
    from nokaze_tv import core as c
    core, ran = make_core(tmp_path, monkeypatch)
    core.store.data["profiles"] = [{"id": "a", "name": "Ana", "kid": False, "allowed_apps": []}, {"id": "b", "name": "Ben", "kid": True, "allowed_apps": []}]
    kept = []

    async def keep(plan):
        kept.append(core.surround.tone)
    core.surround.keep, core.surround.active = keep, True
    with pytest.raises(c.Refused):
        go(core.op_sound_character({"character": "warm"}))                   # nobody is signed in
    go(core.op_choose_profile({"id": "a"}))
    assert core.sound_view()["character"] == "natural" and core.sound_view()["custom"] is None and core.surround.tone == (0, 0, 0)
    go(core.op_sound_character({"character": "cinema"}))
    assert core.surround.tone == (4, 0, 2) and kept[-1] == (4, 0, 2) and core.sound_view()["name"] == "Cinema"
    go(core.op_sound_character({"character": "custom"}))                     # their own starts from what was chosen
    assert core.sound_view()["custom"] == [4, 0, 2] and core.sound_view()["name"] == "Custom" and core.surround.tone == (4, 0, 2)
    go(core.op_sound_character({"custom": [5, -1, 99]}))
    assert core.surround.tone == (5, -1, 6) and core.state()["sound"]["tone"] == [5, -1, 6]
    with pytest.raises(c.Refused):
        go(core.op_sound_character({"character": "loudest"}))
    core.profile_id = None                                                   # Ben, a kid, signs in: his own, untouched by Ana's
    core.profile_id = "b"
    go(core.apply_sound())
    assert core.surround.tone == (0, 0, 0) and kept[-1] == (0, 0, 0)
    go(core.op_sound_character({"character": "night"}))                      # a kid may choose theirs too
    assert core.surround.tone == (-6, 2, 0)
    go(core.op_leave_profile({}))
    assert core.surround.tone == (0, 0, 0)                                   # nobody signed in: as it was made
    go(core.op_choose_profile({"id": "a"}))
    assert core.surround.tone == (5, -1, 6) and core.store.profile("b")["sound"] == {"character": "night"}
    go(core.op_sound_character({"character": "warm"}))
    assert core.store.profile("a")["sound"] == {"character": "warm", "custom": [5, -1, 6]}      # their own is kept for later
    core.surround.active = False
    with pytest.raises(c.Refused):
        go(core.op_sound_sample({"on": True}))                               # nothing to hear it through


def test_timing_holds_up_when_speaker_and_microphone_run_on_their_own_clocks(tmp_path):
    np = pytest.importorskip("numpy")
    import wave
    from nokaze_tv import tone
    rate = 48000
    rng = np.random.default_rng(3)

    def load(path):
        with wave.open(str(path)) as w:
            return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(float)
    notes, glide = load(surround.pulses(tmp_path / "p.wav", 1, [0])), load(surround.sweep(tmp_path / "s.wav", 1, [0]))

    def room(sent, lag_ms, drift_ppm=0, wander_ms=0.0, level=0.1, noise=0.0, opens_ms=0):
        """What a microphone hears of `sent`: late, with echoes, sliding and wobbling in time as real clocks do,
        through a speaker that may mute itself in silence and open slowly when sound comes back."""
        x = np.concatenate((np.zeros(rate // 2), sent, np.zeros(2 * rate)))
        played = x
        if opens_ms:
            loud = np.convolve(np.abs(x), np.ones(480) / 480, "same") > 0.01 * np.abs(x).max()
            step = np.where(loud, 1 / (opens_ms * rate / 1000), -1 / (0.05 * rate))
            gain, g = np.zeros(len(x)), 0.0
            for i, s in enumerate(step):
                g = min(1.0, max(0.0, g + s))
                gain[i] = g
            played = x * gain
        t = np.arange(len(x), dtype=float)
        slide = np.convolve(np.cumsum(rng.standard_normal(len(x))), np.ones(4800) / 4800, "same")
        slide = slide / (np.abs(slide).max() + 1e-9) * wander_ms * rate / 1000
        at = t * (1 + drift_ppm * 1e-6) - lag_ms * rate / 1000 + slide
        y = sum(np.interp(at - late * rate / 1000, t, played, left=0, right=0) * level * loud for late, loud in ((0, 1), (7, 0.5), (19, 0.35), (43, 0.25)))
        return x, y + noise * 32768 * rng.standard_normal(len(y))

    for lag in (37, 412):
        # Clocks that differ and a lateness that wobbles, as with any Bluetooth speaker and USB microphone.
        found = surround.arrival(*room(notes, lag, drift_ppm=300, wander_ms=3, noise=0.01))
        assert abs(found[0] - lag) <= 4 and found[1] >= 2 * surround.SURE
        # Very quiet, in a noisy room, but steady: the more sensitive way still finds it.
        found = surround.arrival(*room(notes, lag, level=0.005, noise=0.01))
        assert found[0] == lag and found[1] >= surround.SURE
        # A speaker that opens slowly after silence swallows the start of every short note. The long tone gets through.
        found = surround.arrival(*room(notes, lag, opens_ms=150, wander_ms=1, drift_ppm=100, noise=0.01, level=0.02))
        assert found[1] < 2 * surround.SURE and (found[1] < surround.SURE or abs(found[0] - lag) <= 3)      # the notes are barely clear, if at all
        sent, heard = room(glide, lag, opens_ms=150, wander_ms=1, drift_ppm=100, noise=0.01, level=0.02)
        by_tone = tone.response(sent / 32768, heard / 32768)
        assert by_tone["clear"] and abs(by_tone["late_ms"] - lag) <= 3
    # Noise alone is never taken for a speaker, by the notes or by the tone: hiss, talk, and hum with clicks.
    x, _ = room(glide, 100)
    count = len(x)
    talk = np.fft.rfft(rng.standard_normal(count))
    talk[(np.fft.rfftfreq(count, 1 / rate) < 200) | (np.fft.rfftfreq(count, 1 / rate) > 3500)] = 0
    talk = np.fft.irfft(talk, count) * (rng.random(count // 9600 + 1) < 0.5).repeat(9600)[:count]
    hum = 300 * np.sin(2 * np.pi * 120 * np.arange(count) / rate) + 30 * rng.standard_normal(count)
    hum[rng.integers(0, count, 6)] += 20000
    for noise in (300 * rng.standard_normal(count), 3000 * talk / np.abs(talk).max() + 30 * rng.standard_normal(count), hum):
        got = tone.response(x / 32768, noise / 32768)
        assert not (got and got["clear"])
        xn, _ = room(notes, 100)
        assert surround.arrival(xn, np.resize(noise, len(xn)))[1] < surround.SURE


def test_measuring_checks_its_own_work_and_sets_loudness_only_from_the_seat(tmp_path, monkeypatch):
    from nokaze_tv import core as c, tone
    core, ran = make_core(tmp_path, monkeypatch)
    names = ["bar", "a", "b"]
    plan = core.surround_plan()
    plan.update(on=True, speakers=[speaker("bar", "front"), speaker("a", "rear_left"), speaker("b", "rear_right")])
    box = core.surround
    box.active, box.mics = True, [{"source": "mic", "label": "Mic"}]
    box.present = [{"id": n, "sink": s, "label": s, "bluetooth": False} for n, s in enumerate(names)]
    flat = [0.0] * len(tone.BANDS)
    asked, script = [], []

    async def nothing(*a, **k):
        return None

    async def port(source):
        return "mic:capture_MONO"

    async def calibrate(plan, port, tell=None, timing_only=False):
        asked.append(timing_only)
        lateness = script.pop(0)                          # how late each speaker really is at that moment, before its delay
        if lateness is None:
            raise surround.Problem("nothing heard")
        heard = {s["sink"]: lateness[s["sink"]] + s["delay_ms"] for s in plan["speakers"] if s["sink"] in lateness}
        speakers, late = surround.settle(plan["speakers"], surround.at_seat(heard, plan["speakers"], plan.get("mic")))
        return {"speakers": speakers, "late_ms": late, "heard": heard, "missed": [n for n in names if n not in heard],
                "curves": {} if timing_only else {n: flat for n in heard}, "levels": {} if timing_only else {n: -6.0 if n == "b" else 0.0 for n in heard},
                "unsure": {}, "noisy": [], "room": None, "swept": {}, "by_tone": [], "unclear": []}
    box.look, box.keep, box.mic_port, box.calibrate = nothing, nothing, port, calibrate
    delays = lambda: {s["sink"]: s["delay_ms"] for s in plan["speakers"]}

    # Right the first time: one more pass confirms it, and that is all.
    steady = {"bar": 60, "a": 180, "b": 240}
    script[:] = [steady, steady]
    got = go(core.op_surround_measure({"source": "mic"}))
    assert asked == [False, True] and delays() == {"bar": 180, "a": 60, "b": 0}
    assert got["passes"] == 2 and got["left_over_ms"] == 0 and got["at_seat"] and got["loudness_set"]
    assert [s["volume"] for s in plan["speakers"]][2] == 1.0 and plan["speakers"][0]["volume"] < 0.9      # the quiet one sets the level
    # A speaker whose lateness had changed by the time it was checked: put right, and checked once more.
    asked.clear()
    script[:] = [steady, {**steady, "a": 195}, {**steady, "a": 195}]
    got = go(core.op_surround_measure({"source": "mic"}))
    assert asked == [False, True, True] and delays() == {"bar": 180, "a": 45, "b": 0}
    assert got["passes"] == 3 and got["left_over_ms"] == 0
    # A couple of ms is left alone: Bluetooth speakers wobble by that much, and chasing it helps nobody.
    asked.clear()
    script[:] = [steady, {**steady, "a": 182}]
    got = go(core.op_surround_measure({"source": "mic"}))
    assert asked == [False, True] and delays()["a"] == 60 and got["left_over_ms"] == 2
    # One that keeps changing: put right after the last pass too, and said not to be checked after that.
    asked.clear()
    script[:] = [steady, {**steady, "a": 200}, {**steady, "a": 170}]
    got = go(core.op_surround_measure({"source": "mic"}))
    assert asked == [False, True, True] and delays()["a"] == 70 and got["passes"] == 3 and got["left_over_ms"] is None
    # Nothing heard on the check: what the first pass set stays.
    asked.clear()
    script[:] = [steady, None]
    got = go(core.op_surround_measure({"source": "mic"}))
    assert delays() == {"bar": 180, "a": 60, "b": 0} and got["left_over_ms"] is None and core.listening is None
    # With the microphone by the TV only the timing is set: loudness and room correction are made for the seat.
    for s in plan["speakers"]:
        s["volume"], s["eq"] = 1.0, [[100.0, 3.0, -3.0]]
    plan["mic"] = {"where": "front", "distance_m": 3.0}
    asked.clear()
    script[:] = [steady, steady]
    got = go(core.op_surround_measure({"source": "mic"}))
    assert not got["at_seat"] and not got["loudness_set"] and all(s["volume"] == 1.0 and s["eq"] == [[100.0, 3.0, -3.0]] for s in plan["speakers"])
    assert all(row["filters"] is None for row in got["speakers"]) and got["passes"] == 2


def test_a_pitch_that_rings_is_turned_down_and_the_microphones_own_colour_is_left_alone():
    from nokaze_tv import tone
    import math
    at = lambda hz: tone.BANDS.index(min(tone.BANDS, key=lambda b: abs(b - hz)))
    # The front speaker as a microphone with a bright top hears it: rising smoothly above 3 kHz, and one pitch, 800 Hz, ringing.
    bright = [4.0 * min(1.0, max(0.0, math.log2(c / 3000))) for c in tone.BANDS]
    front = list(bright)
    front[at(800)] += 6.0
    filters = tone.design(front)
    assert len(filters) == 1 and abs(filters[0][0] - 800) < 10 and filters[0][1] == 3.0 and -6.0 <= filters[0][2] <= -4.0   # one narrow cut, there
    assert tone.design(bright) == []                                    # a smooth slope is not the speaker's fault: nothing done
    dip = list(bright)
    dip[at(1600)] -= 8.0
    assert tone.design(dip) == []                                       # a hole is sound cancelling itself at the seat: lifting it only strains the speaker
    wild = list(bright)
    wild[at(2000)] += 15.0
    assert tone.design(wild)[0][2] == tone.RING_DEEPEST                 # never more than 6 dB, whatever it heard
    # The others are brought towards the front as it sounds once that is put right, not made to ring along.
    plan = [speaker("bar", "front"), speaker("a", "rear_left")]
    tuned, _ = tone.tune(plan, {"bar": front, "a": list(bright)}, {"bar": 0.0, "a": 0.0})
    by = {s["sink"]: s for s in tuned}
    assert len(by["bar"]["eq"]) == 1 and by["a"]["eq"] == []
    honky = list(bright)
    honky[at(800)] += 6.0                                               # a rear speaker that rings the same way loses it too
    tuned, _ = tone.tune(plan, {"bar": front, "a": honky}, {"bar": 0.0, "a": 0.0})
    cut = {s["sink"]: s for s in tuned}["a"]["eq"]
    assert len(cut) == 1 and abs(cut[0][0] - 800) < 10 and cut[0][2] <= -4.0


def test_the_chime_times_two_speakers_at_once_by_their_own_notes(tmp_path):
    np = pytest.importorskip("numpy")
    import wave
    rate = 48000
    rng = np.random.default_rng(11)
    path = surround.chime_pair(tmp_path / "chime.wav", 4, [2], [0, 1])
    with wave.open(str(path)) as w:
        assert w.getnchannels() == 4 and 2.4 <= w.getnframes() / rate <= 2.6             # short: two and a half seconds
        sound = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").reshape(-1, 4).astype(float)
    came, stayed = sound[:, 2], sound[:, 0]
    assert np.array_equal(sound[:, 0], sound[:, 1]) and not sound[:, 3].any() and np.abs(came).max() > 8000 and np.abs(stayed).max() > 8000
    assert abs(float(np.dot(came, stayed))) < 0.2 * float(np.dot(came, came))             # the two runs of notes are not alike

    def late(x, ms, loud):
        out = np.zeros(len(x) + 2 * rate)
        at = rate // 2 + int(ms * rate / 1000)
        for echo, share in ((0, 1.0), (9, 0.4), (31, 0.25)):
            k = at + int(echo * rate / 1000)
            out[k:k + len(x)] += x * loud * share
        return out
    pad = lambda x: np.concatenate((np.zeros(rate // 2), x, np.zeros(2 * rate - rate // 2)))
    talk = np.fft.rfft(rng.standard_normal(len(came) + 2 * rate))
    freq = np.fft.rfftfreq(len(came) + 2 * rate, 1 / rate)
    talk[(freq < 200) | (freq > 3500)] = 0
    film = np.fft.irfft(talk, len(came) + 2 * rate)
    film = film / np.abs(film).max() * 6000                                               # a show that goes on playing meanwhile
    for own_ms, ref_ms in ((210, 240), (395, 150), (120, 121)):
        mic = late(came, own_ms, 0.2) + late(stayed, ref_ms, 0.3) + film + 60 * rng.standard_normal(len(film))
        own, ref = surround.arrival(pad(came), mic), surround.arrival(pad(stayed), mic)
        assert own[1] >= surround.SURE and ref[1] >= surround.SURE and abs(own[0] - own_ms) <= 1 and abs(ref[0] - ref_ms) <= 1
    # One of the two silent (switched off again, or turned right down): it is not made up from the other's notes.
    mic = late(stayed, 240, 0.3) + 60 * rng.standard_normal(len(film))
    assert surround.arrival(pad(came), mic)[1] < surround.SURE and surround.arrival(pad(stayed), mic)[1] >= surround.SURE


def test_a_speaker_that_comes_back_is_set_right_against_one_that_stayed():
    plan = [speaker("bar", "front", 180), speaker("a", "rear_left", 60), speaker("b", "rear_right", 0)]
    by = lambda speakers: {s["sink"]: s["delay_ms"] for s in speakers}
    # It came back 35 ms slower than before: heard 35 ms after the one that stayed. It waits 35 ms less.
    new, late, move = surround.rejoin(plan, 240, "a", 275, 240)
    assert by(new) == {"bar": 180, "a": 25, "b": 0} and late == 240 and move == -35
    # Faster than before: it waits longer. Nobody else moves.
    new, late, move = surround.rejoin(plan, 240, "a", 200, 240)
    assert by(new) == {"bar": 180, "a": 100, "b": 0} and move == 40
    # So much slower that it is now the slowest of all: it can't be hurried, so everyone else waits more, and the picture too.
    new, late, move = surround.rejoin(plan, 240, "a", 340, 240)
    assert by(new) == {"bar": 220, "a": 0, "b": 40} and late == 280 and move == -100
    # The slowest one came back quicker: now nobody needs to wait as long.
    new, late, move = surround.rejoin(plan, 240, "b", 200, 240)
    assert by(new) == {"bar": 140, "a": 20, "b": 0} and late == 200 and move == 40
    assert by(plan) == {"bar": 180, "a": 60, "b": 0}                                      # the plan given in is not touched
    assert surround.rejoin(plan, None, "a", 250, 240)[1] is None


def test_the_chime_plays_when_a_bluetooth_speaker_comes_back_and_only_then(tmp_path, monkeypatch):
    from nokaze_tv import core as c
    core, ran = make_core(tmp_path, monkeypatch)
    rear_l, rear_r = "bluez_output.AA_BB_CC_11_22_33.1", "bluez_output.DD_EE_FF_44_55_66.1"
    plan = core.surround_plan()
    plan.update(on=True, late_ms=240, speakers=[speaker("alsa_output.hdmi", "front", 180), speaker(rear_l, "rear_left", 60), speaker(rear_r, "rear_right", 0)],
                mic={"source": "mic"})
    box = core.surround
    box.active, box.mics = True, [{"source": "mic", "label": "Mic"}]
    everyone = [{"id": n, "sink": s["sink"], "label": s["sink"], "bluetooth": False} for n, s in enumerate(plan["speakers"])]
    box.present = list(everyone)
    clock, chimes, heard = [1000.0], [], {}
    monkeypatch.setattr(c.time, "monotonic", lambda: clock[0])

    async def port(source):
        return "mic:capture_MONO"

    async def time_against(port, speakers, sink, stayed):
        chimes.append((sink, stayed))
        return heard.get(sink)

    async def keep(plan):
        return None
    box.mic_port, box.time_against, box.keep = port, time_against, keep
    delays = lambda: {s["sink"]: s["delay_ms"] for s in plan["speakers"]}
    look = lambda: go(core.chime_returned(plan))

    # At start every Bluetooth speaker has just connected: both are timed, against the wired front one, once they have settled.
    heard.update({rear_l: (240, 240), rear_r: (252, 240)})
    look()
    assert chimes == []                                                 # not at once: a connection needs a moment
    clock[0] += 7
    look()
    assert chimes == [(rear_l, "alsa_output.hdmi"), (rear_r, "alsa_output.hdmi")]
    assert delays() == {"alsa_output.hdmi": 192, rear_l: 72, rear_r: 0} and plan["late_ms"] == 252     # the right one is 12 ms slower: the others wait for it
    assert [s["by_ms"] for s in core.chimed["speakers"]] == [0, -12] and core.surround_view()["chime"]["last"]["against"] == "alsa_output.hdmi"
    # Nothing comes or goes: no chime, however long it plays.
    chimes.clear()
    clock[0] += 3600
    look()
    assert chimes == []
    # One goes away and comes back 30 ms quicker than it was.
    box.present = [s for s in everyone if s["sink"] != rear_l]
    look()
    box.present = list(everyone)
    heard[rear_l] = (210, 240)
    look()
    clock[0] += 7
    look()
    assert chimes == [(rear_l, "alsa_output.hdmi")] and delays()[rear_l] == 102 and delays()[rear_r] == 0
    # Not heard clearly, twice: it is left exactly as it was, and the screen says so.
    chimes.clear()
    box.present = [s for s in everyone if s["sink"] != rear_r]
    look()
    box.present = list(everyone)
    heard[rear_r] = None
    before = delays()
    look()
    clock[0] += 7
    look()
    assert chimes == [(rear_r, "alsa_output.hdmi")] * 2 and delays() == before and core.chimed["speakers"] == [{"label": rear_r, "by_ms": None}]
    # Switched off in Fine-tune, the microphone unplugged, or never measured: no chime, and none later out of the blue.
    for change in ("off", "no mic", "never measured"):
        chimes.clear()
        plan["chime"], box.mics, plan["mic"] = change != "off", [] if change == "no mic" else [{"source": "mic", "label": "Mic"}], {} if change == "never measured" else {"source": "mic"}
        box.present = [s for s in everyone if s["sink"] != rear_l]
        look()
        box.present = list(everyone)
        look()
        clock[0] += 7
        look()
        plan["chime"], box.mics, plan["mic"] = True, [{"source": "mic", "label": "Mic"}], {"source": "mic"}
        clock[0] += 60
        look()
        assert chimes == [], change
    # A wired speaker that comes back keeps its timing: only Bluetooth changes it.
    box.present = [s for s in everyone if s["sink"] != "alsa_output.hdmi"]
    look()
    box.present = list(everyone)
    look()
    clock[0] += 7
    look()
    assert chimes == []
    go(core.op_surround_chime({"on": False}))
    assert plan["chime"] is False and core.surround_view()["chime"] == {"on": False, "ready": True, "last": core.chimed}
