#!/usr/bin/env python3
"""Arabic video-ad renderer: 1080x1920 MP4 from shop photos + copy.

- Ken Burns motion on every photo, crossfade transitions (no jump cuts)
- Arabic text shaped correctly: Pillow's Raqm/HarfBuzz layout (direction rtl)
  when available, otherwise arabic_reshaper + python-bidi
- palette derived from the shop logo (or explicit)
- end card with shop name, tagline, offer and phone
- optional royalty-free music bed (self-synthesised)

Usage: python3 render_ad.py config.json
"""
import json
import math
import os
import subprocess
import sys

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, features
import numpy as np

try:
    import arabic_reshaper
    from bidi.algorithm import get_display
    HAS_RESHAPER = True
except Exception:
    HAS_RESHAPER = False

HAS_RAQM = features.check("raqm")

W, H = 1080, 1920
FPS = 30
OVERSAMPLE = 1.10

_HERE = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(_HERE, "fonts") if os.path.isdir(os.path.join(_HERE, "fonts")) else _HERE
FONT_HEAD = os.path.join(FONT_DIR, "Cairo-var.ttf")
FONT_BODY = os.path.join(FONT_DIR, "Tajawal-Bold.ttf")
FONT_BODY_REG = os.path.join(FONT_DIR, "Tajawal-Regular.ttf")

DEFAULTS = {"bg": "#141414", "accent": "#C9A227", "text": "#F4EFEC"}
RTL_KW = {"direction": "rtl", "language": "ar"}


# ---------------------------------------------------------------- text engine
def shape(s):
    if not s or HAS_RAQM or not HAS_RESHAPER:
        return s
    return get_display(arabic_reshaper.reshape(s))


def load_font(path, size, weight=None):
    f = ImageFont.truetype(path, int(size))
    if weight is not None:
        try:
            f.set_variation_by_axes([weight])
        except Exception:
            pass
    return f


def t_width(draw, text, font, rtl=True):
    kw = RTL_KW if rtl else {"direction": "ltr"}
    if HAS_RAQM:
        b = draw.textbbox((0, 0), text, font=font, **kw)
    else:
        b = draw.textbbox((0, 0), shape(text) if rtl else text, font=font)
    return b[2] - b[0]


def put_line(draw, cx, y, text, font, fill, rtl=True):
    kw = RTL_KW if rtl else {"direction": "ltr"}
    if HAS_RAQM:
        draw.text((cx, y), text, font=font, fill=fill, anchor="ma", **kw)
    else:
        draw.text((cx, y), shape(text) if rtl else text, font=font, fill=fill, anchor="ma")


def wrap(draw, text, font, max_w):
    words = text.split()
    lines, cur = [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if t_width(draw, trial, font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def fit_block(draw, text, font_path, max_w, sizes, weight=None, allow_two=True):
    """Largest size that keeps the text on one line; fall back to two lines."""
    for size in sizes:
        font = load_font(font_path, size, weight)
        if t_width(draw, text, font) <= max_w:
            return font, [text]
    if not allow_two:
        font = load_font(font_path, sizes[-1], weight)
        return font, wrap(draw, text, font, max_w)
    for size in sizes:
        font = load_font(font_path, size, weight)
        lines = wrap(draw, text, font, max_w)
        if len(lines) <= 2:
            return font, lines
    font = load_font(font_path, sizes[-1], weight)
    return font, wrap(draw, text, font, max_w)


def text_layer(lines, font, color, line_gap=0.10, pad=40, bar_color=None):
    """RGBA layer: optional gold bar on top, then centred lines with soft shadow."""
    asc, desc = font.getmetrics()
    line_h = int((asc + desc) * (1 + line_gap))
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    widths = [t_width(probe, l, font) for l in lines]
    w = int(max(widths) if widths else 1) + pad * 2
    top = 44 if bar_color else 10
    h = top + line_h * len(lines) + 12
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    if bar_color:
        d = ImageDraw.Draw(layer)
        bw = 96
        d.rounded_rectangle([w / 2 - bw / 2, 6, w / 2 + bw / 2, 14], radius=4,
                            fill=bar_color + (240,))

    sh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    for i, line in enumerate(lines):
        put_line(sd, w / 2, top + i * line_h + 4, line, font, (0, 0, 0, 200))
    layer = Image.alpha_composite(layer, sh.filter(ImageFilter.GaussianBlur(26)))

    d = ImageDraw.Draw(layer)
    for i, line in enumerate(lines):
        put_line(d, w / 2, top + i * line_h, line, font, color)
    return layer


# ------------------------------------------------------------------- palette
def derive_palette(logo_path):
    pal = dict(DEFAULTS)
    if not logo_path or not os.path.exists(logo_path):
        return pal
    try:
        im = Image.open(logo_path).convert("RGBA")
        flat = Image.new("RGB", im.size, (0, 0, 0))
        flat.paste(im, mask=im.split()[3])
        flat = flat.resize((160, 160))
        q = flat.quantize(colors=8, method=Image.MEDIANCUT)
        cols = q.convert("RGB").getcolors(160 * 160) or []
        cols.sort(reverse=True)
        rgb = [c[1] for c in cols if sum(c[1]) > 24]
        if not rgb:
            return pal

        def sat(c):
            mx, mn = max(c), min(c)
            return 0 if mx == 0 else (mx - mn) / mx

        dark = min(rgb, key=lambda c: 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2])
        if sum(dark) / 3 < 70 and sat(dark) < 0.35:
            pal["bg"] = "#%02X%02X%02X" % dark
        cand = [c for c in rgb if sat(c) > 0.25 and max(c) > 90]
        if cand:
            best = max(cand, key=lambda c: sat(c) * (max(c) / 255) ** 0.5)
            pal["accent"] = "#%02X%02X%02X" % best
            if sum(dark) / 3 >= 70 or sat(dark) >= 0.35:
                pal["bg"] = "#%02X%02X%02X" % tuple(int(c * 0.16) for c in best)
        light = max(rgb, key=lambda c: sum(c))
        if sum(light) / 3 > 170:
            pal["text"] = "#%02X%02X%02X" % light
    except Exception:
        pass
    return pal


def hex2rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


# ------------------------------------------------------------------ geometry
def cover(im, w, h):
    im = im.convert("RGB")
    sw, sh = im.size
    scale = max(w / sw, h / sh)
    im = im.resize((max(w, int(sw * scale + 0.5)), max(h, int(sh * scale + 0.5))), Image.LANCZOS)
    sw, sh = im.size
    return im.crop(((sw - w) // 2, (sh - h) // 2, (sw - w) // 2 + w, (sh - h) // 2 + h))


def ease(t):
    t = min(max(t, 0.0), 1.0)
    return 0.5 - 0.5 * math.cos(math.pi * t)


def ken_burns(src, t, z0=1.0, z1=1.12, dx=0.0, dy=0.0):
    ow, oh = src.size
    e = ease(t)
    z = z0 + (z1 - z0) * e
    cw, ch = ow / z, oh / z
    sx, sy = (ow - cw) / 2, (oh - ch) / 2
    cx = sx + dx * sx * (2 * e - 1)
    cy = sy + dy * sy * (2 * e - 1)
    cx = min(max(cx, 0), ow - cw)
    cy = min(max(cy, 0), oh - ch)
    return src.crop((cx, cy, cx + cw, cy + ch)).resize((W, H), Image.LANCZOS)


def make_vignette():
    y, x = np.ogrid[:H, :W]
    cx, cy = W / 2, H * 0.46
    r = np.sqrt(((x - cx) / (W * 0.80)) ** 2 + ((y - cy) / (H * 0.68)) ** 2)
    v = 1.0 - 0.38 * np.clip(r - 0.45, 0, None) ** 1.5
    return np.clip(v, 0.45, 1.0).astype(np.float32)[..., None]


def grade(a):
    a = np.clip((a - 0.5) * 1.07 + 0.5, 0, 1)
    a[..., 0] *= 1.015
    a[..., 2] *= 0.985
    return np.clip(a, 0, 1)


# --------------------------------------------------------------------- pieces
def scene_text_layer(scene, pal, probe):
    blocks = []
    max_w = W - 170
    if scene.get("headline"):
        font, lines = fit_block(probe, scene["headline"], FONT_HEAD, max_w,
                                range(96, 56, -4), weight=700)
        blocks.append(text_layer(lines, font, hex2rgb(pal["text"]) + (255,),
                                 bar_color=hex2rgb(pal["accent"])))
    if scene.get("sub"):
        font, lines = fit_block(probe, scene["sub"], FONT_BODY, max_w,
                                range(58, 40, -2))
        blocks.append(text_layer(lines, font, hex2rgb(pal["accent"]) + (255,), pad=30))
    if not blocks:
        return None
    tw = max(b.width for b in blocks)
    th = sum(b.height for b in blocks) + 6
    layer = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    y = 0
    for b in blocks:
        layer.paste(b, ((tw - b.width) // 2, y), b)
        y += b.height + 6
    return layer


def build_logo(path, size=600):
    im = Image.open(path).convert("RGBA")
    a = np.asarray(im).copy()
    rgb = a[..., :3].astype(np.int16)
    corner = rgb[3, 3]
    a[..., 3] = np.where((np.abs(rgb - corner).sum(axis=2) < 30), 0, a[..., 3])
    return Image.fromarray(a).resize((size, size), Image.LANCZOS)


def end_card(cfg, pal, logo, t):
    bg = hex2rgb(pal["bg"])
    acc = hex2rgb(pal["accent"])
    txt = hex2rgb(pal["text"])
    card = Image.new("RGB", (W, H), bg)

    cy = int(H * 0.27)
    glow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(glow).ellipse([W / 2 - 520, cy - 520, W / 2 + 520, cy + 520], fill=95)
    glow = glow.filter(ImageFilter.GaussianBlur(150))
    tint = Image.new("RGB", (W, H), tuple(int(c * 0.40 + 14) for c in acc))
    card = Image.composite(tint, card, glow)

    d = ImageDraw.Draw(card)
    a_in = ease(min(t / 0.5, 1.0))
    if logo is not None:
        s = 0.90 + 0.10 * ease(min(t / 0.6, 1.0))
        size = int(370 * s)
        lg = logo.resize((size, size), Image.LANCZOS)
        lg.putalpha(lg.getchannel("A").point(lambda v: int(v * a_in)))
        card.paste(lg, ((W - size) // 2, cy - size // 2), lg)
        rr = int(size / 2 + 26)
        d.ellipse([W / 2 - rr, cy - rr, W / 2 + rr, cy + rr], outline=acc, width=3)

    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    blocks = []
    font, lines = fit_block(probe, cfg["business"], FONT_HEAD, W - 220,
                            range(132, 70, -6), weight=800, allow_two=False)
    blocks.append(text_layer(lines, font, txt + (255,), pad=30))
    if cfg.get("tagline"):
        font2, l2 = fit_block(probe, cfg["tagline"], FONT_BODY_REG, W - 280,
                              range(58, 38, -2), allow_two=False)
        blocks.append(text_layer(l2, font2, acc + (255,), pad=24))
    if cfg.get("offer"):
        font3, l3 = fit_block(probe, cfg["offer"], FONT_BODY, W - 220,
                              range(64, 42, -2))
        blocks.append(text_layer(l3, font3, txt + (255,), pad=24))

    gaps = [0, 12, 24]
    stack_h = sum(b.height for b in blocks) + sum(gaps[:len(blocks) - 1])
    y = int(H * 0.455)
    for i, b in enumerate(blocks):
        if i:
            y += gaps[min(i, len(gaps) - 1)]
        card.paste(b, ((W - b.width) // 2, y), b)
        y += b.height

    if cfg.get("phone"):
        phone = cfg["phone"]
        pf = load_font(FONT_BODY, 64)
        pw = t_width(probe, phone, pf, rtl=False)
        asc, desc = pf.getmetrics()
        pad_x, pad_y = 60, 26
        bw, bh = int(pw) + pad_x * 2, asc + desc + pad_y * 2
        bx, by = (W - bw) // 2, max(y + 46, int(H * 0.83))
        d.rounded_rectangle([bx, by, bx + bw, by + bh], radius=bh // 2,
                            outline=acc, width=5)
        put_line(d, W / 2, by + pad_y, phone, pf, txt, rtl=False)
    return card


def _paste(arr, rgba, x, y):
    h, w = rgba.shape[:2]
    x0, y0 = max(x, 0), max(y, 0)
    x1, y1 = min(x + w, arr.shape[1]), min(y + h, arr.shape[0])
    if x1 <= x0 or y1 <= y0:
        return
    sub = rgba[y0 - y:y1 - y, x0 - x:x1 - x]
    a = sub[..., 3:4]
    arr[y0:y1, x0:x1] = arr[y0:y1, x0:x1] * (1 - a) + sub[..., :3] * a


# ----------------------------------------------------------------------- main
def _grade_lut():
    """One 768-entry table: gentle contrast + a touch of warmth. C-speed, no arrays."""
    r, g, b = [], [], []
    for v in range(256):
        x = v / 255.0
        y = min(max((x - 0.5) * 1.07 + 0.5, 0.0), 1.0)
        r.append(int(min(255, y * 255 * 1.015)))
        g.append(int(y * 255))
        b.append(int(min(255, y * 255 * 0.985)))
    return r + g + b


GRADE_LUT = _grade_lut()


def _multiplier(pal):
    """uint8 RGB multiplier carrying the vignette + the lower-half text band."""
    y, x = np.ogrid[:H, :W]
    cx, cy = W / 2, H * 0.46
    r = np.sqrt(((x - cx) / (W * 0.80)) ** 2 + ((y - cy) / (H * 0.68)) ** 2)
    v = 1.0 - 0.38 * np.clip(r - 0.45, 0, None) ** 1.5
    v = np.clip(v, 0.45, 1.0)
    band = np.zeros((H, W), dtype=np.float32)
    y0, y1 = int(H * 0.34), int(H * 0.97)
    ramp = np.linspace(0, 1, y1 - y0, dtype=np.float32) ** 1.5
    band[y0:y1, :] = (0.56 * ramp)[:, None]
    m = (v * (1.0 - band) * 255).astype(np.uint8)
    return Image.fromarray(np.dstack([m, m, m]), "RGB")


class SceneCache:
    """Keep at most two oversampled source photos in memory."""

    def __init__(self, paths, ow, oh, keep=2):
        self.paths, self.ow, self.oh, self.keep = paths, ow, oh, keep
        self.cache = {}
        self.order = []

    def get(self, i):
        if i in self.cache:
            return self.cache[i]
        im = cover(Image.open(self.paths[i]), self.ow, self.oh)
        self.cache[i] = im
        self.order.append(i)
        while len(self.order) > self.keep:
            old = self.order.pop(0)
            if old != i:
                self.cache.pop(old, None)
        return im


def render(cfg, out_path, music=None, progress=None, start=0, end=None):
    pal = dict(DEFAULTS)
    pal.update(cfg.get("palette") or derive_palette(cfg.get("logo")))

    dur = float(cfg.get("duration", 24))
    scenes = cfg["scenes"]
    fade = float(cfg.get("crossfade", 0.7))
    n = len(scenes)
    seg = (dur + fade * (n - 1)) / n

    ow, oh = int(W * OVERSAMPLE), int(H * OVERSAMPLE)
    photo_idx = {}
    paths = []
    for sc in scenes:
        if sc.get("type") == "card":
            continue
        photo_idx[id(sc)] = len(paths)
        paths.append(sc["image"])
    cache = SceneCache(paths, ow, oh)

    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    overlays = [None if sc.get("type") == "card" else scene_text_layer(sc, pal, probe)
                for sc in scenes]
    logo = build_logo(cfg["logo"]) if cfg.get("logo") and os.path.exists(cfg["logo"]) else None
    mult = _multiplier(pal)

    def compose(i, local, tt):
        sc = scenes[i]
        if sc.get("type") == "card":
            return end_card(cfg, pal, logo, tt)
        m = sc.get("motion") or {}
        img = ken_burns(cache.get(photo_idx[id(sc)]), local, m.get("z0", 1.0),
                        m.get("z1", 1.12), m.get("dx", 0.0), m.get("dy", 0.0))
        img = img.point(GRADE_LUT)
        img = ImageChops.multiply(img, mult)
        lay = overlays[i]
        if lay is not None:
            a = ease(min(tt / 0.6, 1.0))
            if i < n - 1:
                a *= ease(min(max((seg - tt) / 0.5, 0.0), 1.0))
            if a > 0.01:
                if a < 0.999:
                    lay = lay.copy()
                    lay.putalpha(lay.getchannel("A").point(lambda v: int(v * a)))
                rise = int(22 * (1 - ease(min(tt / 0.6, 1.0))))
                canvas = img.convert("RGBA")
                canvas.alpha_composite(lay, ((W - lay.width) // 2,
                                             int(H * 0.855) - lay.height + rise))
                img = canvas.convert("RGB")
        return img

    total_frames = int(round(dur * FPS))
    end = total_frames if end is None else min(end, total_frames)
    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
           "-r", str(FPS), "-i", "-"]
    has_music = bool(music and os.path.exists(music))
    if has_music:
        cmd += ["-i", music]
    cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-threads", "1",
            "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.2",
            "-x264-params", "keyint=60:min-keyint=30:rc-lookahead=5:ref=1:bframes=0",
            "-movflags", "+faststart"]
    if has_music:
        cmd += ["-c:a", "aac", "-b:a", "160k", "-shortest"]
    cmd += [out_path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)

    for f in range(start, end):
        t = f / FPS
        layers = []
        for i in range(n):
            s0 = i * (seg - fade)
            s1 = s0 + seg
            if not (s0 - 1e-6 <= t < s1):
                continue
            w = 1.0
            if i > 0:
                w = min(w, (t - s0) / fade)
            if i < n - 1:
                w = min(w, (s1 - t) / fade)
            w = min(max(w, 0.0), 1.0)
            if w > 0:
                layers.append((w, compose(i, (t - s0) / seg, t - s0)))

        if not layers:
            frame = Image.new("RGB", (W, H), hex2rgb(pal["bg"]))
        elif len(layers) == 1:
            frame = layers[0][1]
        else:
            (w0, a), (w1, b) = layers[0], layers[1]
            frame = Image.blend(a, b, w1 / (w0 + w1))

        proc.stdin.write(frame.tobytes())
        if progress and f % 60 == 0:
            progress(f, total_frames)

    proc.stdin.close()
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg failed")
    return out_path


if __name__ == "__main__":
    with open(sys.argv[1]) as fh:
        conf = json.load(fh)
    start = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    end = int(sys.argv[3]) if len(sys.argv) > 3 else None
    out = sys.argv[4] if len(sys.argv) > 4 else (conf.get("out") or "/downloads/ad.mp4")
    music = conf.get("music") if start == 0 and end is None else None
    render(conf, out, music=music, start=start, end=end,
           progress=lambda f, t: print(f"\r{f}/{t}", end="", flush=True))
    print("\nwrote", out)
