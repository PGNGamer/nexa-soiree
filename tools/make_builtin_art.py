"""Paints the built-in landscapes. Only needed if you want to change them."""
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, str(Path(__file__).parent.parent / "system_files/usr/lib/nokaze"))
from nokaze_tv.art import tones  # noqa: E402

W, H = 3840, 2160
OUT = Path(__file__).parent.parent / "system_files/usr/lib/nokaze/nokaze_tv/art"


def noise(rng, w, h, cells_x, cells_y):
    grid = (rng.random((cells_y + 2, cells_x + 2)) * 255).astype("uint8")
    img = Image.fromarray(grid).resize((w, h), Image.BICUBIC)
    return np.asarray(img, dtype="float32") / 255


def fbm(rng, w, h, cx, cy, octaves=6, fall=0.55):
    total, amp, norm = np.zeros((h, w), "float32"), 1.0, 0
    for o in range(octaves):
        total += amp * noise(rng, w, h, cx * 2**o, cy * 2**o)
        norm += amp
        amp *= fall
    return total / norm


def rgb(h):
    return np.array([int(h[i:i + 2], 16) for i in (1, 3, 5)], "float32")


def ramp(t, stops):
    pos = [p for p, _ in stops]
    cols = np.array([rgb(c) for _, c in stops])
    return np.stack([np.interp(t, pos, cols[:, i]) for i in range(3)], -1)


def paint(seed, sky, near, far, layers, horizon, sun=None, glow="#ffffff", rough=1.0, water=None):
    rng = np.random.default_rng(seed)
    y = np.linspace(0, 1, H, dtype="float32")[:, None] * np.ones((1, W), "float32")
    x = np.linspace(0, 1, W, dtype="float32")[None, :] * np.ones((H, 1), "float32")
    warp = fbm(rng, W, H, 2, 9, 6)
    img = ramp(np.clip(y / horizon + (warp - 0.5) * 0.45, 0, 1), sky).astype("float32")
    if sun:
        d = np.hypot((x - sun[0]) * W / H, y - sun[1])
        img += (rgb(glow) - img) * np.clip(np.exp(-d * 4.2) * 0.75, 0, 1)[..., None]
        disc = np.clip((sun[2] - d) * 260 + (warp - .5) * 2, 0, 1)
        img += (rgb(glow) - img) * disc[..., None] * 0.95
    strokes = fbm(rng, W, H, 6, 90, 4, 0.7) - 0.5
    img += strokes[..., None] * 34
    for i in range(layers):
        t = i / max(1, layers - 1)
        base = horizon + (1.0 - horizon) * (t ** 1.35) * 0.80
        amp = (0.05 + 0.12 * t) * rough
        line = np.zeros(W, "float32")
        for o, a in ((3, 1), (7, .5), (17, .22), (41, .10), (110, .035 * rough)):
            pts = rng.random(o + 4)
            line += a * np.interp(np.linspace(0, o + 2.9, W), np.arange(o + 4), pts)
        top = base - amp * (line / 1.8 - 0.35)
        mask = np.clip((y - top[None]) * H / 2.2, 0, 1)
        col = rgb(far) * (1 - t) + rgb(near) * t
        depth = np.clip((y - top[None]) / 0.22, 0, 1)
        tex = fbm(rng, W, H, 5, 26, 6, 0.62) - 0.5
        lit = col * (1.16 - 0.36 * depth[..., None]) + tex[..., None] * (30 + 22 * t)
        img = img * (1 - mask[..., None]) + lit * mask[..., None]
    if water:
        m = np.clip((y - water[0]) * H / 3, 0, 1)
        flip = img[::-1]
        shift = int((2 * water[0] - 1) * H)
        refl = np.roll(flip, shift, axis=0)
        ripple = fbm(rng, W, H, 3, 160, 4, .7) - .5
        surf = refl * 0.62 + rgb(water[1]) * 0.38 + ripple[..., None] * 46
        img = img * (1 - m[..., None]) + surf * m[..., None]
    weave = rng.normal(0, 3.2, (H, W, 1)).astype("float32")
    return Image.fromarray(np.clip(img + weave, 0, 255).astype("uint8"))


SCENES = {
    "01-ochre-hills": ("Ochre hills, late light", dict(seed=11, horizon=.52, layers=6, sun=(.70, .36, .055), glow="#ffe9b8",
        sky=[(0, "#4b6275"), (.45, "#a9a48e"), (.8, "#e3b169"), (1, "#eec583")], far="#b98f62", near="#33261b")),
    "02-fjord": ("Still water before rain", dict(seed=27, horizon=.44, layers=4, rough=1.7, sun=None,
        sky=[(0, "#27343f"), (.5, "#5f7784"), (1, "#c3cdc8")], far="#7e97a0", near="#22343a", water=(.75, "#2d434a"))),
    "03-red-mesa": ("Red ground, green sky", dict(seed=39, horizon=.56, layers=5, sun=(.24, .30, .04), glow="#fff0d6",
        sky=[(0, "#2f5a5a"), (.5, "#7fa693"), (1, "#e8d2a4")], far="#c8785a", near="#4a1c18")),
    "04-winter-dusk": ("Winter dusk", dict(seed=52, horizon=.50, layers=6, rough=1.3, sun=(.58, .47, .03), glow="#ffd9c4",
        sky=[(0, "#1f2647"), (.45, "#5b5a8a"), (.8, "#c78d97"), (1, "#f0b9a0")], far="#8e84a8", near="#1b1f38")),
    "05-moss-valley": ("Moss valley in the morning", dict(seed=68, horizon=.40, layers=7, sun=(.82, .24, .05), glow="#fbf6d0",
        sky=[(0, "#7c9aa0"), (.6, "#c5cdb4"), (1, "#ecdfae")], far="#a3ad86", near="#1f2c1b")),
}

if __name__ == "__main__":
    for stem, (title, scene) in SCENES.items():
        img = paint(**scene)
        img.save(OUT / f"{stem}.jpg", quality=84, progressive=True)
        (OUT / f"{stem}.json").write_text(json.dumps(
            {"title": title, "artist": "", "date": "", "place": "Built in", **tones(img)}, indent=1))
        print(stem, (OUT / f"{stem}.jpg").stat().st_size // 1024, "KB", tones(img))
