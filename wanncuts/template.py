"""Reference-video analysis (pacing, look) and music beat detection."""
from __future__ import annotations

import subprocess
from pathlib import Path

import cv2
import numpy as np

from . import config
from .cull import sample_video


# -------------------------------------------------------------------- beats

def load_audio(path: str | Path, sr: int = 22050, max_s: float = 240.0) -> np.ndarray:
    cmd = [config.ffmpeg_exe(), "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path),
           "-vn", "-ac", "1", "-ar", str(sr), "-t", str(max_s), "-f", "s16le", "-"]
    p = subprocess.run(cmd, capture_output=True, **config._no_window())
    return np.frombuffer(p.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def detect_beats(path: str | Path) -> dict | None:
    """Estimate tempo and a beat grid. Returns None when there is no usable audio."""
    sr, hop, win = 22050, 512, 1024
    y = load_audio(path, sr)
    if len(y) < sr * 3:
        return None
    n = 1 + (len(y) - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    spec = np.abs(np.fft.rfft(y[idx] * np.hanning(win), axis=1))
    spec = np.log1p(10 * spec)
    flux = np.maximum(0, np.diff(spec, axis=0)).sum(axis=1)
    flux = flux - np.convolve(flux, np.ones(43) / 43, mode="same")
    flux = np.maximum(0, flux)
    if flux.max() <= 0:
        return None
    flux /= flux.max()
    fps = sr / hop
    lags = np.arange(int(fps * 60 / 190), int(fps * 60 / 70) + 1)
    ac = np.array([float(np.dot(flux[:-l], flux[l:])) for l in lags])
    bpm_of = 60.0 * fps / lags
    ac *= np.exp(-0.5 * (np.log2(bpm_of / 120.0) / 0.9) ** 2)  # gentle pull toward ~120
    coarse = float(lags[int(np.argmax(ac))])
    # refine period and phase with a comb over the whole track (sub-frame accuracy,
    # otherwise the grid drifts away from the music after a few seconds)
    xs = np.arange(len(flux), dtype=np.float64)
    smooth = np.convolve(flux, np.hanning(5) / np.hanning(5).sum(), mode="same")
    period, best_phase, best = coarse, 0.0, -1.0
    for per in np.arange(coarse * 0.95, coarse * 1.05, 0.02):
        for ph in np.arange(0, per, 1.0):
            v = float(np.interp(np.arange(ph, len(flux) - 1, per), xs, smooth).mean())
            if v > best:
                best, period, best_phase = v, float(per), float(ph)
    for ph in np.arange(max(0.0, best_phase - 1), best_phase + 1, 0.1):
        v = float(np.interp(np.arange(ph, len(flux) - 1, period), xs, smooth).mean())
        if v > best:
            best, best_phase = v, float(ph)
    lead = win / sr  # an onset shows up one analysis window after it starts
    beats = (np.arange(best_phase, len(flux), period) / fps + lead).tolist()
    best_phase += lead * fps
    return {"bpm": round(60.0 * fps / period, 1), "interval": period / fps,
            "first_beat": best_phase / fps, "beats": [round(b, 3) for b in beats],
            "duration": len(y) / sr}


# ---------------------------------------------------------------- reference

def analyze_reference(path: str | Path, frames_dir: Path) -> dict:
    """Measure how a reference edit is cut: shot lengths, rhythm, look."""
    path = Path(path)
    info = config.probe(path)
    fps = 10
    prev_hist = None
    cuts = [0.0]
    sat, lum, con = [], [], []
    i = 0
    last_cut = 0
    for rgb in sample_video(path, fps=fps, size=160):
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        hist = cv2.calcHist([rgb], [0, 1, 2], None, [6, 6, 6], [0, 256] * 3).flatten()
        hist /= max(1.0, hist.sum())
        if prev_hist is not None and float(np.abs(hist - prev_hist).sum()) > 0.75 and i - last_cut >= 2:
            cuts.append(i / fps)
            last_cut = i
        prev_hist = hist
        sat.append(float(hsv[..., 1].mean()) / 255)
        lum.append(float(hsv[..., 2].mean()) / 255)
        con.append(float(rgb.mean(axis=2).std()) / 255)
        i += 1
    dur = info["duration"] or i / fps
    lens = np.diff(cuts + [dur]).tolist() if dur > 0 else []
    lens = [round(float(x), 2) for x in lens if x > 0.05]
    w, h = info["width"], info["height"]
    if abs(info.get("rotation", 0)) in (90, 270):
        w, h = h, w
    third = max(1, len(lens) // 3)
    out = {
        "name": path.name, "duration": round(dur, 2), "width": w, "height": h,
        "shots": len(lens), "shot_lengths": lens[:80],
        "median_shot": round(float(np.median(lens)), 2) if lens else 0,
        "pace_start": round(float(np.mean(lens[:third])), 2) if lens else 0,
        "pace_end": round(float(np.mean(lens[-third:])), 2) if lens else 0,
        "saturation": round(float(np.mean(sat)), 3) if sat else 0,
        "brightness": round(float(np.mean(lum)), 3) if lum else 0,
        "contrast": round(float(np.mean(con)), 3) if con else 0,
        "frames": [],
    }
    beats = detect_beats(path) if info["has_audio"] else None
    if beats:
        out["bpm"] = beats["bpm"]
    # a handful of stills so the model can see the style (text, framing, grade)
    frames_dir.mkdir(parents=True, exist_ok=True)
    picks = cuts[:: max(1, len(cuts) // 8)][:8] if len(cuts) > 1 else [dur * k / 5 for k in range(1, 5)]
    for k, t in enumerate(picks):
        f = frames_dir / f"ref_{k:02d}.jpg"
        p = config.run_ffmpeg(["-ss", f"{t + 0.15:.2f}", "-i", str(path), "-frames:v", "1",
                               "-vf", "scale=320:320:force_original_aspect_ratio=decrease",
                               "-q:v", "5", str(f)], timeout=60)
        if p.returncode == 0 and f.exists():
            out["frames"].append(str(f))
    return out


def download_reference(url: str, dest_dir: Path) -> Path:
    """Fetch a reference video from a link with yt-dlp (best effort; many sites block it)."""
    try:
        import yt_dlp  # type: ignore
    except Exception as e:  # pragma: no cover
        raise RuntimeError("Link download needs yt-dlp (pip install yt-dlp). "
                           "You can also save the video yourself and pick the file.") from e
    dest_dir.mkdir(parents=True, exist_ok=True)
    opts = {"outtmpl": str(dest_dir / "reference.%(ext)s"), "format": "mp4/best", "quiet": True,
            "noplaylist": True, "overwrites": True, "ffmpeg_location": config.ffmpeg_exe()}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            return Path(ydl.prepare_filename(info))
    except Exception as e:
        raise RuntimeError("Could not download that link (the site may block downloads or need a "
                           "login). Save the video to your PC and choose the file instead.") from e
