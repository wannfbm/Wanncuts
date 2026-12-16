"""Name title card: a bold name (and an optional second line) that slides and fades in at the
start of a video, stays a few seconds, then fades away. Drawn as an image and overlaid, so it
works with any ffmpeg build (the Windows one has no libass)."""
from __future__ import annotations

from pathlib import Path

from . import config

START, HOLD, FADE = 0.3, 2.5, 0.3     # seconds: appears at START, stays HOLD, fades over FADE
ACCENT = (255, 106, 0)                # orange bar and second line, like the reference video


def _font(px: int):
    from PIL import ImageFont
    for n in (str(config.FONT_PATH), "arialbd.ttf", "DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(n, px)
        except OSError:
            continue
    return ImageFont.load_default()


def title_png(name: str, sub: str, w: int, h: int, out: Path) -> Path | None:
    """The card as a transparent full-frame PNG (lower-left third), or None if there is no name."""
    from PIL import Image, ImageDraw, ImageFilter
    name, sub = (name or "").strip()[:60].upper(), (sub or "").strip()[:80]
    if not name:
        return None
    portrait = h > w
    size = round(0.085 * w) if portrait else round(0.07 * h)
    max_w = w * 0.84
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    while size > 20 and probe.textlength(name, font=_font(size)) > max_w:
        size = int(size * 0.92)
    f1 = _font(size)
    sub_px = max(14, round(size * 0.45))
    while sub_px > 12 and sub and probe.textlength(sub, font=_font(sub_px)) > max_w:
        sub_px = int(sub_px * 0.92)
    f2 = _font(sub_px)
    x = round(0.07 * w)
    bar_w = max(4, round(size * 0.09))
    gap = round(size * 0.28)
    top = round(0.64 * h) if portrait else round(0.70 * h)
    tx = x + bar_w + gap
    name_h = round(size * 1.05)
    total = name_h + (round(sub_px * 1.35) if sub else 0)

    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.rectangle([x, top, x + bar_w, top + total], fill=ACCENT + (255,))
    d.text((tx, top), name, font=f1, fill=(255, 255, 255, 255))
    if sub:
        d.text((tx, top + name_h), sub, font=f2, fill=ACCENT + (255,))
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.text((tx, top + size * 0.04), name, font=f1, fill=(0, 0, 0, 190))
    if sub:
        sd.text((tx, top + name_h + sub_px * 0.04), sub, font=f2, fill=(0, 0, 0, 190))
    shadow = shadow.filter(ImageFilter.GaussianBlur(max(2, size * 0.06)))
    img = Image.alpha_composite(shadow, layer)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, compress_level=1)
    return out


def card_graph(w: int, h: int, pre: str = "") -> str:
    """ffmpeg graph: input 0 = the video, input 1 = the card PNG (looped). Output label [out]."""
    t_end = START + HOLD
    return (f"[0:v]{pre}setpts=PTS-STARTPTS[b];"
            f"[1:v]format=rgba,fade=t=in:st={START}:d={FADE}:alpha=1,fade=t=out:st={t_end}:d={FADE}:alpha=1[c];"
            f"[b][c]overlay=x='-0.05*W*pow(max(0,1-(t-{START})/{FADE}),2)':y=0:eof_action=pass:format=auto,"
            "format=yuv420p[out]")


def add_title_card(video: str, name: str, sub: str, progress, out: str | Path | None = None) -> str:
    """Write a copy of the video with the card on it. Default name: <video>_titled.mp4 beside it."""
    src = Path(video)
    if not src.is_file():
        raise ValueError("That video file was not found.")
    if not (name or "").strip():
        raise ValueError("Type a name for the title card.")
    info = config.probe(src)
    w, h = info["width"], info["height"]
    if abs(info.get("rotation", 0)) in (90, 270):
        w, h = h, w
    if not w or not h:
        raise ValueError("Could not read that video.")
    if out is None:
        from .subtitles import _free_name
        out = _free_name(src.with_name(f"{src.stem}_titled.mp4"))
    out = Path(out)
    work = config.WORK_DIR / "titlecard"
    work.mkdir(parents=True, exist_ok=True)
    png = title_png(name, sub, w, h, work / f"card_{abs(hash((name, sub, w, h))) % 10**10}.png")
    from .render import _hdr_chain
    pre = ",".join(_hdr_chain()) + "," if info.get("hdr") and _hdr_chain() else ""
    progress("Adding the title card", 0.05)
    dur = float(info.get("duration") or 0)
    args = ["-i", str(src.resolve()), "-loop", "1", "-t", f"{START + HOLD + FADE + 0.5:.2f}", "-i", str(png),
            "-filter_complex", card_graph(w, h, pre), "-map", "[out]", *config.video_enc(w, h)]
    args += (["-map", "0:a?", "-c:a", "aac", "-b:a", "192k"] if info["has_audio"] else ["-an"])
    args += (["-t", f"{dur:.3f}"] if dur else []) + ["-movflags", "+faststart", str(out.resolve())]
    if dur:
        config.run_ffmpeg_progress(args, dur, lambda f: progress("Adding the title card", 0.05 + 0.94 * f),
                                   what="Adding the title card")
    else:
        config.run_ffmpeg_checked(args, what="Adding the title card", timeout=3600)
    progress("Done", 1.0)
    return str(out)
