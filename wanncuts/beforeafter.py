"""Before/after exports for social media: a swipe slider video, a split image and a 2-photo carousel.

The two shots are lined up automatically (feature matching) when they were taken from slightly
different spots, then cropped the same way so the swipe looks seamless.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import config

SIZES = {"4:5": (1080, 1350), "1:1": (1080, 1080), "9:16": (1080, 1920), "16:9": (1920, 1080)}


def load_image(item: dict, tmp: Path) -> np.ndarray:
    """Full-resolution BGR image of a photo, or the middle frame of a video moment."""
    if item["kind"] == "photo":
        from PIL import ImageOps
        img = ImageOps.exif_transpose(Image.open(item["path"])).convert("RGB")
        return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
    t = (float(item.get("start", 0)) + float(item.get("end", 0))) / 2
    out = tmp / f"_frame_{item['id']}.png"
    config.run_ffmpeg(["-ss", f"{t:.3f}", "-i", item["path"], "-frames:v", "1", str(out)], timeout=120)
    img = cv2.imread(str(out))
    out.unlink(missing_ok=True)
    if img is None:
        raise ValueError(f"Could not read a frame from {item['name']}.")
    return img


def _inner_rect(mask: np.ndarray) -> tuple[int, int, int, int]:
    """Largest-ish axis-aligned rectangle fully inside the valid area of a warped image."""
    x0, y0, x1, y1 = 0, 0, mask.shape[1], mask.shape[0]
    for _ in range(400):
        sub = mask[y0:y1, x0:x1]
        if sub.size == 0:
            break
        edges = {"t": sub[0].mean(), "b": sub[-1].mean(), "l": sub[:, 0].mean(), "r": sub[:, -1].mean()}
        worst = min(edges, key=edges.get)
        if edges[worst] >= 0.999:
            break
        step = max(1, int(0.004 * max(mask.shape)))
        if worst == "t":
            y0 += step
        elif worst == "b":
            y1 -= step
        elif worst == "l":
            x0 += step
        else:
            x1 -= step
    return x0, y0, x1, y1


def align(before: np.ndarray, after: np.ndarray) -> tuple[np.ndarray, np.ndarray, bool]:
    """Warp 'after' onto 'before' when the camera moved a little. Returns both cropped to the shared area."""
    h, w = before.shape[:2]
    after = cv2.resize(after, (w, h), interpolation=cv2.INTER_AREA) if after.shape[:2] != (h, w) else after
    scale = 1200 / max(h, w)
    small = lambda im: cv2.cvtColor(cv2.resize(im, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA),  # noqa: E731
                                    cv2.COLOR_BGR2GRAY)
    orb = cv2.ORB_create(4000)
    ka, da = orb.detectAndCompute(small(before), None)
    kb, db = orb.detectAndCompute(small(after), None)
    if da is None or db is None or len(ka) < 30 or len(kb) < 30:
        return before, after, False
    matches = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(db, da, k=2)
    good = [m for m, n in (p for p in matches if len(p) == 2) if m.distance < 0.75 * n.distance]
    if len(good) < 25:
        return before, after, False
    src = np.float32([kb[m.queryIdx].pt for m in good]) / scale
    dst = np.float32([ka[m.trainIdx].pt for m in good]) / scale
    H, inl = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
    if H is None or inl is None or inl.sum() < 25:
        return before, after, False
    # refuse wild warps (wrong match): the corners may not move more than a quarter of the image
    corners = np.float32([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
    moved = cv2.perspectiveTransform(corners, H).reshape(-1, 2) - corners.reshape(-1, 2)
    if np.abs(moved).max() > 0.25 * max(w, h):
        return before, after, False
    warped = cv2.warpPerspective(after, H, (w, h), flags=cv2.INTER_LINEAR)
    mask = cv2.warpPerspective(np.ones((h, w), np.uint8), H, (w, h), flags=cv2.INTER_NEAREST)
    x0, y0, x1, y1 = _inner_rect(mask.astype(np.float32))
    if (x1 - x0) * (y1 - y0) < 0.5 * w * h:
        return before, after, False
    return before[y0:y1, x0:x1], warped[y0:y1, x0:x1], True


def fit(img: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """Crop to the target aspect (centered) and resize."""
    W, H = size
    h, w = img.shape[:2]
    if w / h > W / H:
        nw = int(h * W / H)
        x = (w - nw) // 2
        img = img[:, x:x + nw]
    else:
        nh = int(w * H / W)
        y = (h - nh) // 2
        img = img[y:y + nh]
    return cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA)


def _font(px: int):
    try:
        return ImageFont.truetype(str(config.FONT_PATH), px)
    except OSError:
        return ImageFont.load_default()


def label(img: np.ndarray, text: str, side: str) -> np.ndarray:
    """Draw a dark rounded tag with the label at the bottom left or right."""
    if not text.strip():
        return img
    h, w = img.shape[:2]
    pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)).convert("RGBA")
    layer = Image.new("RGBA", pil.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    f = _font(int(min(w, h) * 0.065))
    t = text.strip().upper()
    tw = d.textlength(t, font=f)
    bb = d.textbbox((0, 0), t, font=f)
    th = bb[3] - bb[1]
    pad_x, pad_y, m = int(th * 0.7), int(th * 0.45), int(min(w, h) * 0.045)
    bw, bh = int(tw + 2 * pad_x), int(th + 2 * pad_y)
    x = m if side == "left" else w - m - bw
    y = h - m - bh
    d.rounded_rectangle([x, y, x + bw, y + bh], radius=bh // 2, fill=(0, 0, 0, 150))
    d.text((x + pad_x, y + pad_y - bb[1]), t, font=f, fill=(255, 255, 255, 255))
    out = Image.alpha_composite(pil, layer).convert("RGB")
    return cv2.cvtColor(np.asarray(out), cv2.COLOR_RGB2BGR)


def _handle(frame: np.ndarray, x: int) -> None:
    """White divider with a round handle and two arrows, drawn in place."""
    h, w = frame.shape[:2]
    lw = max(3, w // 270)
    cv2.rectangle(frame, (x - lw // 2, 0), (x + (lw + 1) // 2, h), (255, 255, 255), -1)
    r = int(min(w, h) * 0.045)
    cy = h // 2
    cv2.circle(frame, (x, cy), r + 2, (40, 40, 40), -1, cv2.LINE_AA)
    cv2.circle(frame, (x, cy), r, (255, 255, 255), -1, cv2.LINE_AA)
    a = int(r * 0.42)
    for s in (-1, 1):
        tip = (x + s * int(r * 0.62), cy)
        pts = np.array([tip, (tip[0] - s * a, cy - a), (tip[0] - s * a, cy + a)], np.int32)
        cv2.fillPoly(frame, [pts], (30, 30, 30), cv2.LINE_AA)


def _ease(u: float) -> float:
    u = max(0.0, min(1.0, u))
    return u * u * (3 - 2 * u)


def slider_positions(fps: int) -> list[float]:
    """Divider position (0 = all 'before', 1 = all 'after') for each frame of a ~5.5 s loop."""
    keys = [(0.0, 0.0), (0.7, 0.0), (2.1, 1.0), (2.8, 1.0), (3.8, 0.5), (5.4, 0.5)]
    out = []
    for i in range(int(keys[-1][0] * fps)):
        t = i / fps
        for (t0, v0), (t1, v1) in zip(keys, keys[1:]):
            if t0 <= t <= t1:
                out.append(v0 + (v1 - v0) * _ease((t - t0) / max(1e-6, t1 - t0)))
                break
    return out


def export(before_item: dict, after_item: dict, out_dir: Path, stem: str, aspect: str = "4:5",
           labels: tuple[str, str] = ("AVANT", "APRÈS"), do_align: bool = True,
           outputs: tuple[str, ...] = ("slider", "split", "carousel"), progress=lambda m, f: None) -> dict:
    size = SIZES.get(aspect, SIZES["4:5"])
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / "_tmp_ba"
    tmp.mkdir(exist_ok=True)
    try:
        progress("Loading the two shots", 0.05)
        b = load_image(before_item, tmp)
        a = load_image(after_item, tmp)
        aligned = False
        if do_align:
            progress("Lining up the two shots", 0.15)
            b, a, aligned = align(b, a)
        if not aligned and a.shape[:2] != b.shape[:2]:
            a = fit(a, (b.shape[1], b.shape[0]))
        b, a = fit(b, size), fit(a, size)
        bl = label(b, labels[0], "right")   # 'before' label sits on the side that stays 'before' longest
        al = label(a, labels[1], "left")
        files: dict[str, str] = {}
        W, H = size
        if "split" in outputs:
            img = bl.copy()
            img[:, : W // 2] = al[:, : W // 2]
            _handle(img, W // 2)
            p = out_dir / f"{stem}_split.jpg"
            cv2.imwrite(str(p), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
            files["split"] = str(p)
        if "carousel" in outputs:
            for k, im in (("before", label(b, labels[0], "left")), ("after", al)):
                p = out_dir / f"{stem}_{k}.jpg"
                cv2.imwrite(str(p), im, [cv2.IMWRITE_JPEG_QUALITY, 95])
                files[k] = str(p)
        if "slider" in outputs:
            fps = config.FPS
            pos = slider_positions(fps)
            frames = tmp / "f"
            frames.mkdir(exist_ok=True)
            for i, u in enumerate(pos):
                x = int(round(u * W))
                fr = bl.copy()
                if x > 0:
                    fr[:, :x] = al[:, :x]
                if 0 < u < 1 or (0.45 < u < 0.55):
                    _handle(fr, min(W - 2, max(2, x)))
                cv2.imwrite(str(frames / f"{i:04d}.jpg"), fr, [cv2.IMWRITE_JPEG_QUALITY, 92])
                if i % 20 == 0:
                    progress("Drawing the swipe", 0.3 + 0.5 * i / len(pos))
            p = out_dir / f"{stem}_slider.mp4"
            progress("Encoding the swipe video", 0.85)
            config.run_ffmpeg_checked(["-framerate", str(fps), "-i", str(frames / "%04d.jpg"),
                                       "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                                       *config.video_enc(W, H), "-c:a", "aac", "-b:a", "128k", "-shortest",
                                       "-movflags", "+faststart", str(p)], what="Before/after video")
            files["slider"] = str(p)
        progress("Done", 1.0)
        return {"files": files, "aligned": aligned, "out_dir": str(out_dir)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
