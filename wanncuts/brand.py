"""Brand kits: a client's logo, color, watermark and outro card, saved once and reused.

Stored on this PC only, in <WannCuts>/brands/ (not uploaded to GitHub).
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from . import config

BRAND_DIR = config.APP_DIR / "brands"
POSITIONS = ["top_right", "top_left", "bottom_right", "bottom_left"]


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "brand"


def _index() -> Path:
    BRAND_DIR.mkdir(exist_ok=True)
    return BRAND_DIR / "brands.json"


def list_brands() -> list[dict]:
    try:
        data = json.loads(_index().read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def get(name: str | None) -> dict | None:
    if not name:
        return None
    return next((b for b in list_brands() if b["name"].lower() == str(name).lower()), None)


def clean(b: dict) -> dict:
    col = str(b.get("color") or "#D63200")
    if not re.match(r"^#[0-9a-fA-F]{6}$", col):
        col = "#D63200"
    wm = b.get("watermark") or {}
    ou = b.get("outro") or {}
    lines = ou.get("lines") or []
    if isinstance(lines, str):
        lines = lines.splitlines()
    return {
        "name": str(b.get("name") or "").strip()[:60],
        "logo": str(b.get("logo") or ""),
        "color": col,
        "watermark": {"on": bool(wm.get("on", True)),
                      "pos": wm.get("pos") if wm.get("pos") in POSITIONS else "top_right",
                      "size": max(0.06, min(0.4, float(wm.get("size") or 0.16))),
                      "opacity": max(0.2, min(1.0, float(wm.get("opacity") or 0.85)))},
        "outro": {"on": bool(ou.get("on", True)),
                  "title": str(ou.get("title") or "").strip()[:60],
                  "lines": [str(x).strip()[:60] for x in lines if str(x).strip()][:4],
                  "duration": max(1.5, min(6.0, float(ou.get("duration") or 2.5)))},
    }


def save(b: dict, logo_src: str | None = None, old_name: str | None = None) -> dict:
    b = clean(b)
    if not b["name"]:
        raise ValueError("Give the brand a name.")
    d = BRAND_DIR / _slug(b["name"])
    d.mkdir(parents=True, exist_ok=True)
    if logo_src:
        src = Path(str(logo_src).strip().strip('"'))
        if not src.is_file():
            raise ValueError("The logo file was not found.")
        from PIL import Image
        im = Image.open(src).convert("RGBA")
        im.thumbnail((1600, 1600))
        dst = d / "logo.png"
        im.save(dst)
        b["logo"] = str(dst)
    elif old_name and old_name.lower() != b["name"].lower():   # renamed: carry the logo over
        prev = get(old_name)
        if prev and prev.get("logo") and Path(prev["logo"]).exists():
            dst = d / "logo.png"
            shutil.copyfile(prev["logo"], dst)
            b["logo"] = str(dst)
    brands = [x for x in list_brands() if x["name"].lower() not in {b["name"].lower(), (old_name or "").lower()}]
    brands.append(b)
    brands.sort(key=lambda x: x["name"].lower())
    _index().write_text(json.dumps(brands, indent=1, ensure_ascii=False), encoding="utf-8")
    return b


def delete(name: str) -> None:
    brands = [x for x in list_brands() if x["name"].lower() != name.lower()]
    _index().write_text(json.dumps(brands, indent=1, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- rendering
def _rgb(hexcol: str) -> tuple[int, int, int]:
    return tuple(int(hexcol[i:i + 2], 16) for i in (1, 3, 5))


def watermark_png(b: dict, w: int, h: int, cache: Path) -> Path | None:
    """The logo at its final size and opacity, ready to overlay."""
    logo = b.get("logo")
    if not (b["watermark"]["on"] and logo and Path(logo).exists()):
        return None
    from PIL import Image
    im = Image.open(logo).convert("RGBA")
    lw = max(24, int(w * b["watermark"]["size"]))
    im = im.resize((lw, max(1, int(im.height * lw / im.width))), Image.LANCZOS)
    a = im.getchannel("A").point(lambda v: int(v * b["watermark"]["opacity"]))
    im.putalpha(a)
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"wm_{_slug(b['name'])}_{w}x{h}.png"
    im.save(out)
    return out


def watermark_xy(b: dict, w: int, h: int) -> tuple[str, str]:
    m = int(0.045 * min(w, h))
    pos = b["watermark"]["pos"]
    x = f"{m}" if pos.endswith("left") else f"W-w-{m}"
    # keep clear of the platform buttons and caption at the bottom of vertical videos
    bottom = int(0.20 * h) if h > w else m
    y = f"{m + (int(0.03 * h) if h > w else 0)}" if pos.startswith("top") else f"H-h-{bottom}"
    return x, y


def outro_png(b: dict, w: int, h: int, cache: Path) -> Path:
    """The end card: dark background tinted with the brand color, logo, title and contact lines."""
    from PIL import Image, ImageDraw, ImageFont
    col = _rgb(b["color"])
    img = Image.new("RGB", (w, h), (14, 15, 18))
    # soft glow of the brand color in the middle
    glow = Image.new("L", (w, h), 0)
    gd = ImageDraw.Draw(glow)
    r = int(0.55 * min(w, h))
    gd.ellipse([w // 2 - r, int(h * 0.42) - r, w // 2 + r, int(h * 0.42) + r], fill=110)
    from PIL import ImageFilter
    glow = glow.filter(ImageFilter.GaussianBlur(r // 2))
    img = Image.composite(Image.new("RGB", (w, h), col), img, glow)
    d = ImageDraw.Draw(img)
    y = int(h * 0.30) if h > w else int(h * 0.22)
    logo = b.get("logo")
    if logo and Path(logo).exists():
        lg = Image.open(logo).convert("RGBA")
        lw = int(min(w, h) * 0.42)
        lg = lg.resize((lw, max(1, int(lg.height * lw / lg.width))), Image.LANCZOS)
        if lg.height > h * 0.3:
            k = h * 0.3 / lg.height
            lg = lg.resize((max(1, int(lg.width * k)), int(lg.height * k)), Image.LANCZOS)
        img.paste(lg, ((w - lg.width) // 2, y), lg)
        y += lg.height + int(h * 0.04)
    else:
        y = int(h * 0.38)

    def font(px):
        try:
            return ImageFont.truetype(str(config.FONT_PATH), px)
        except OSError:
            return ImageFont.load_default()

    def center(text, px, fill):
        nonlocal y
        f = font(px)
        while d.textlength(text, font=f) > w * 0.88 and px > 14:
            px = int(px * 0.9)
            f = font(px)
        d.text(((w - d.textlength(text, font=f)) / 2, y), text, font=f, fill=fill,
               stroke_width=max(1, px // 30), stroke_fill=(0, 0, 0))
        y += int(px * 1.25)

    unit = min(w, h)
    if b["outro"]["title"]:
        center(b["outro"]["title"].upper(), int(unit * 0.085), (255, 255, 255))
        y += int(unit * 0.01)
    for k, line in enumerate(b["outro"]["lines"]):
        center(line, int(unit * 0.05), col if k == 0 else (230, 232, 236))
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"outro_{_slug(b['name'])}_{w}x{h}.png"
    img.save(out)
    return out


def render_outro(b: dict, w: int, h: int, fps: float, out: Path, cache: Path, enc: list[str]) -> Path:
    """Outro clip: the card fades in and slowly pushes in."""
    png = outro_png(b, w, h, cache)
    dur = b["outro"]["duration"]
    n = int(round(dur * fps))
    z = f"1+0.05*on/{max(1, n - 1)}"
    vf = (f"scale={w * 2}:{h * 2},zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={n}:s={w}x{h}:fps={fps},"
          f"fade=t=in:st=0:d=0.35,format=yuv420p")
    config.run_ffmpeg_checked(["-loop", "1", "-framerate", str(fps), "-i", str(png), "-vf", vf,
                               "-frames:v", str(n), *enc, str(out)], what="Rendering the outro card", timeout=600)
    return out
