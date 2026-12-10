"""Post helpers: a cover image (thumbnail) and a caption file for each version."""
from __future__ import annotations

from pathlib import Path

from . import config


def make_cover(video: str, at: float | None, title: str, out: Path, duration: float) -> Path | None:
    """Grab a frame of the finished video and draw the title big on it."""
    from PIL import Image, ImageDraw, ImageFont
    t = at if isinstance(at, (int, float)) and 0 <= at < duration else min(1.0, duration / 3)
    frame = out.with_name("_cover_frame.jpg")
    p = config.run_ffmpeg(["-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1", "-q:v", "2", str(frame)], timeout=120)
    if p.returncode != 0 or not frame.exists():
        return None
    img = Image.open(frame).convert("RGB")
    frame.unlink(missing_ok=True)
    w, h = img.size
    title = (title or "").strip().upper()
    if title:
        # darken the lower part a little so the title reads on any image
        shade = Image.new("L", (1, 256))
        for y in range(256):
            shade.putpixel((0, y), int(170 * max(0, (y - 110) / 146) ** 1.5))
        img = Image.composite(Image.new("RGB", (w, h), (0, 0, 0)), img, shade.resize((w, h)))
        d = ImageDraw.Draw(img)
        px = int(min(w, h) * 0.13)

        def font(n):
            try:
                return ImageFont.truetype(str(config.FONT_PATH), n)
            except OSError:
                return ImageFont.load_default()
        words, lines, f = title.split(), [], font(px)
        while True:
            lines, cur = [], ""
            for wd in words:
                test = (cur + " " + wd).strip()
                if cur and d.textlength(test, font=f) > w * 0.86:
                    lines.append(cur)
                    cur = wd
                else:
                    cur = test
            lines.append(cur)
            if len(lines) <= 3 or px < 40:
                break
            px = int(px * 0.88)
            f = font(px)
        lh = int(px * 1.08)
        y = int(h * (0.70 if h > w else 0.62)) - lh * len(lines) // 2
        for ln in lines:
            x = (w - d.textlength(ln, font=f)) / 2
            d.text((x, y), ln, font=f, fill=(255, 255, 255), stroke_width=max(2, px // 14), stroke_fill=(0, 0, 0))
            y += lh
    img.save(out, quality=92)
    return out


def write_caption(plan: dict, out: Path) -> Path | None:
    cap, tags = plan.get("caption") or "", plan.get("hashtags") or []
    if not cap and not tags:
        return None
    out.write_text(cap + ("\n\n" + " ".join("#" + t for t in tags) if tags else "") + "\n", encoding="utf-8")
    return out
