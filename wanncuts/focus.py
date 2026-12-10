"""Smart framing: find where the subject is in a shot, so a crop (e.g. landscape -> vertical)
keeps it in frame instead of always cutting the centre.

Looks at a few frames and weighs faces, movement and detail, with a gentle pull to the centre.
Returns (cx, cy) in 0..1. Results are cached per shot.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np

from . import config

_FACE = None


def _faces():
    global _FACE
    if _FACE is None:
        try:
            import cv2
            p = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
            _FACE = cv2.CascadeClassifier(str(p)) if p.exists() else False
        except Exception:
            _FACE = False
    return _FACE or None


def _video_frames(path: str, start: float, span: float, n: int = 6, w: int = 320) -> list[np.ndarray]:
    frames = []
    for k in range(n):
        t = start + span * (k + 0.5) / n
        p = subprocess.run([config.ffmpeg_exe(), "-v", "error", "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1",
                            "-vf", f"scale={w}:-2", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           capture_output=True, timeout=60, **config._no_window())
        if p.returncode == 0 and p.stdout:
            frames.append(p.stdout)
    if not frames:
        return []
    # all frames share the size of the first decoded one
    info = config.probe(path)
    sw, sh = info["width"], info["height"]
    if abs(info.get("rotation", 0)) in (90, 270):
        sw, sh = sh, sw
    hh = int(round(sh * w / sw / 2) * 2)
    out = []
    for b in frames:
        if len(b) == w * hh * 3:
            out.append(np.frombuffer(b, np.uint8).reshape(hh, w, 3))
    return out


def _photo_frame(path: str, w: int = 320) -> list[np.ndarray]:
    from . import rawimg
    im = rawimg.open_image(path, draft=(w * 2, w * 2)).convert("RGB")
    im.thumbnail((w, w * 4))
    return [np.asarray(im)]


def interest_center(frames: list[np.ndarray]) -> tuple[float, float]:
    import cv2
    if not frames:
        return 0.5, 0.5
    h, w = frames[0].shape[:2]
    acc = np.zeros((h, w), np.float32)
    grays = [cv2.cvtColor(f, cv2.COLOR_RGB2GRAY) for f in frames]
    for g in grays:   # detail: local contrast, smoothed into blobs
        lap = np.abs(cv2.Laplacian(g, cv2.CV_32F, ksize=3))
        lap = cv2.GaussianBlur(lap, (0, 0), w / 40)
        acc += lap / (lap.max() + 1e-6)
    acc /= len(grays)
    if len(grays) > 1:   # movement weighs more than texture
        mot = np.zeros_like(acc)
        for a, b in zip(grays, grays[1:]):
            mot += np.abs(a.astype(np.float32) - b.astype(np.float32))
        mot = cv2.GaussianBlur(mot, (0, 0), w / 30)
        if mot.max() > 8:
            acc += 1.5 * mot / mot.max()
    det = _faces()
    if det is not None:   # faces weigh most
        fm = np.zeros_like(acc)
        for g in grays:
            for (x, y, fw, fh) in det.detectMultiScale(g, 1.15, 5, minSize=(max(12, w // 25),) * 2):
                fm[y:y + fh, x:x + fw] += 1
        if fm.max() > 0:
            acc += 3.0 * cv2.GaussianBlur(fm, (0, 0), w / 30) / fm.max()
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    prior = np.exp(-(((xx / w - 0.5) / 0.38) ** 2 + ((yy / h - 0.5) / 0.38) ** 2))
    acc = acc * (0.35 + 0.65 * prior)
    acc = np.where(acc > np.percentile(acc, 70), acc, 0)   # keep the strongest areas
    tot = acc.sum()
    if tot <= 0:
        return 0.5, 0.5
    cx = float((acc.sum(0) * np.arange(w)).sum() / tot / w)
    cy = float((acc.sum(1) * np.arange(h)).sum() / tot / h)
    # stay calm: pull 10% back to the centre
    return round(0.5 + 0.9 * (cx - 0.5), 3), round(0.5 + 0.9 * (cy - 0.5), 3)


def shot_center(shot: dict, cache: Path) -> tuple[float, float]:
    key = hashlib.sha1(json.dumps([shot.get("path"), round(float(shot.get("src_in") or 0), 2),
                                   round(float(shot.get("duration") or 1), 2), shot.get("kind")]).encode()).hexdigest()[:16]
    f = cache / f"focus_{key}.json"
    if f.exists():
        try:
            v = json.loads(f.read_text())
            return float(v[0]), float(v[1])
        except Exception:
            pass
    try:
        if shot.get("kind") == "photo":
            frames = _photo_frame(shot["path"])
        else:
            span = float(shot.get("duration") or 1) * float(shot.get("speed") or 1)
            frames = _video_frames(shot["path"], float(shot.get("src_in") or 0), max(0.3, span))
        c = interest_center(frames)
    except Exception:
        c = (0.5, 0.5)
    try:
        f.write_text(json.dumps(c))
    except OSError:
        pass
    return c
