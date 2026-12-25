"""Rules that must hold: refresh rates, parental controls, buttons, pairing, storage."""
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "system_files/usr/lib/nexa"))
from nexa_tv import art, controls, parental, phone, refresh, store, system  # noqa: E402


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
    from nexa_tv import icons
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
    """Only the logo shows. "Nexa TV" in the code is swapped for the product name."""
    import re
    here = Path(art.__file__).parent
    assert "Nexa" not in json.loads((here / "product.json").read_text())["name"]
    for f in (here / "art").glob("*.json"):
        assert "Nexa" not in f.read_text()
    for f in [*(here / "web").rglob("*.html"), here / "web/remote/remote.js"]:
        assert "Nexa" not in f.read_text(), f
    code = re.sub(r"/\*.*?\*/", "", (here / "web/tv/app.js").read_text(), flags=re.S)
    assert "Nexa" not in code.replace("Nexa TV", "")


def test_reads_hdr_from_the_tv():
    from nexa_tv import hardware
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
    from nexa_tv import hardware
    dimm = "Memory Device\n\tSize: 16 GB\n\tLocator: DIMM A2\n\tType: DDR5\n\tSpeed: 5600 MT/s\n\tConfigured Memory Speed: 5200 MT/s\n\tManufacturer: Unknown\n\tPart Number: ABC  \n"
    assert hardware.read_dimms("x\n" + dimm + "Memory Device\n\tSize: No Module Installed\n") == ["DIMM A2: 16 GB, DDR5, 5200 MT/s, ABC"]
    va = "VAProfileAV1Profile0 : VAEntrypointVLD\nVAProfileHEVCMain10 : VAEntrypointVLD\nVAProfileH264High : VAEntrypointEncSlice\n"
    assert hardware.read_vainfo(va) == "AV1, HEVC 10-bit"
    assert hardware.size(16 * 2**30) == "16.0 GB" and hardware.size(None) == ""
