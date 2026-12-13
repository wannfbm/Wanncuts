"""Scan a folder, score every photo and video, and keep the best shots.

Photos: sharpness (best local regions, so a sharp subject on a soft background
still scores well), exposure, contrast, and near-duplicate/burst grouping.
Videos: sampled at 4 fps, then the best non-overlapping windows are kept as
candidate segments (sharp, well exposed, some movement but not chaos).
Everything here is local - no AI calls.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from . import config, rawimg

try:  # iPhone HEIC photos
    import pillow_heif

    pillow_heif.register_heif_opener()
except Exception:  # pragma: no cover - optional
    pass

SAMPLE_FPS = 4
SAMPLE_SIZE = 256
WINDOW_S = 3.0


# ----------------------------------------------------------------- scanning

# camera system folders: clip thumbnails, proxies, databases - never real shots
SKIP_DIRS = {"autocut_output", "thmbnl", "sub", "avf_info", "database", "misc", "general", "cache", "proxy", "thumbnail",
             "thumbnails", "@eadir", "$recycle.bin", "system volume information"}


def scan_folder(folder: str | Path) -> tuple[list[Path], list[Path]]:
    folder = Path(folder)
    photos, videos = [], []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d != config.OUTPUT_DIRNAME and not d.startswith(".")
                   and d.lower() not in SKIP_DIRS]
        stems_jpg = {os.path.splitext(f)[0].lower() for f in files
                     if os.path.splitext(f)[1].lower() in config.PHOTO_EXT}
        for f in files:
            if f.startswith("."):
                continue
            stem, ext = os.path.splitext(f)
            ext = ext.lower()
            p = Path(root) / f
            if ext in config.PHOTO_EXT:
                photos.append(p)
            elif ext in rawimg.RAW_EXT:
                if stem.lower() not in stems_jpg:  # RAW+JPEG pairs: the JPEG already represents the shot
                    photos.append(p)
            elif ext in config.VIDEO_EXT:
                videos.append(p)
    return sorted(photos), sorted(videos)


def _sig(p: Path) -> str:
    st = p.stat()
    return f"{st.st_size}-{int(st.st_mtime)}"


# ------------------------------------------------------------------- photos

def _exif_time(img: Image.Image) -> float | None:
    try:
        exif = img.getexif()
        sub = exif.get_ifd(0x8769)
        raw = sub.get(36867) or sub.get(36868) or exif.get(306)
        if raw:
            return dt.datetime.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S").timestamp()
    except Exception:
        pass
    return None


def _local_sharpness(gray: np.ndarray) -> float:
    lap = cv2.Laplacian(gray, cv2.CV_32F)
    h, w = gray.shape
    gh, gw = max(1, h // 4), max(1, w // 4)
    vals = []
    for y in range(0, gh * 4, gh):
        for x in range(0, gw * 4, gw):
            vals.append(float(lap[y:y + gh, x:x + gw].var()))
    vals.sort(reverse=True)
    return float(np.mean(vals[:4]))


def _dhash(gray: np.ndarray) -> int:
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    out = 0
    for b in bits:
        out = (out << 1) | int(b)
    return out


def _frame_metrics(rgb: np.ndarray) -> dict:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    luma = gray.astype(np.float32) / 255.0
    return {
        "sharp": _local_sharpness(gray),
        "luma": float(luma.mean()),
        "contrast": float(luma.std()),
        "hi_clip": float((gray > 250).mean()),
        "lo_clip": float((gray < 6).mean()),
    }


def analyze_photo(path: Path, thumb: Path) -> dict:
    if rawimg.is_raw(path):
        t = rawimg.capture_time(path)
        img = rawimg.open_image(path, draft=(1024, 1024))
        full_w, full_h = rawimg.preview_size(path)
        if (img.width < img.height) != (full_w < full_h):
            full_w, full_h = full_h, full_w
    else:
        with Image.open(path) as im0:
            t = _exif_time(im0)
            full_w, full_h = im0.size
        img = rawimg.open_image(path, draft=(1024, 1024))
        if (img.width < img.height) != (full_w < full_h):
            full_w, full_h = full_h, full_w
    if True:
        img.thumbnail((512, 512))
        rgb = np.asarray(img)
        m = _frame_metrics(rgb)
        m["hash"] = _dhash(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY))
        th = img.copy()
        th.thumbnail((360, 360))
        th.save(thumb, "JPEG", quality=82)
    m.update({"w": full_w, "h": full_h, "time": t if t else path.stat().st_mtime})
    return m


def _exposure_score(m: dict) -> float:
    s = 1.0
    s -= min(0.5, max(0.0, m["hi_clip"] - 0.03) * 2.5)
    s -= min(0.4, max(0.0, m["lo_clip"] - 0.20) * 1.0)
    if m["luma"] < 0.22:
        s -= (0.22 - m["luma"]) * 2.5
    if m["luma"] > 0.72:
        s -= (m["luma"] - 0.72) * 2.0
    return float(max(0.0, min(1.0, s)))


def _rank(values: list[float]) -> list[float]:
    if not values:
        return []
    order = np.argsort(values)
    ranks = np.empty(len(values), dtype=np.float32)
    ranks[order] = np.linspace(0.0, 1.0, len(values)) if len(values) > 1 else [1.0]
    return ranks.tolist()


def _hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def cull_photos(photos: list[Path], pdir: Path, max_keep: int, progress, keep_all: bool = False) -> list[dict]:
    cache_path = pdir / "photos.json"
    cache = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    results: dict[str, dict] = {}
    todo = []
    for p in photos:
        key = str(p)
        c = cache.get(key)
        if c and c.get("sig") == _sig(p) and (pdir / "thumbs" / c["thumb"]).exists():
            results[key] = c
        else:
            todo.append(p)

    def work(p: Path):
        name = "p_" + config.hashlib.sha1(str(p).encode("utf-8")).hexdigest()[:14] + ".jpg"
        m = analyze_photo(p, pdir / "thumbs" / name)
        m["thumb"] = name
        m["sig"] = _sig(p)
        return str(p), m

    done = len(results)
    total = len(photos)
    failed = 0
    if todo:
        with ThreadPoolExecutor(max_workers=min(8, (os.cpu_count() or 4))) as ex:
            futs = [ex.submit(work, p) for p in todo]
            for f in as_completed(futs):
                done += 1
                try:
                    k, m = f.result()
                    results[k] = m
                except Exception:
                    failed += 1
                if done % 10 == 0 or done == total:
                    progress(f"Analyzing photos {done}/{total}", done / max(1, total))
        cache_path.write_text(json.dumps(results), encoding="utf-8")

    items = []
    for p in photos:
        m = results.get(str(p))
        if not m:
            continue
        items.append({"kind": "photo", "path": str(p), "name": p.name, **m})
    if not items:
        return []

    items.sort(key=lambda x: (x["time"], x["name"]))
    sharp_r = _rank([np.log1p(i["sharp"]) for i in items])
    con_r = _rank([i["contrast"] for i in items])
    med_sharp = float(np.median([i["sharp"] for i in items]))
    for i, it in enumerate(items):
        it["id"] = f"P{i + 1:03d}"
        it["exposure"] = _exposure_score(it)
        it["score"] = round(0.6 * sharp_r[i] + 0.25 * it["exposure"] + 0.15 * con_r[i], 4)
        it["keep"] = False
        it["reason"] = ""
        if it["luma"] < 0.07:
            it["reason"] = "too dark"
        elif it["hi_clip"] > 0.40:
            it["reason"] = "blown out"
        elif it["sharp"] < 0.22 * med_sharp:
            it["reason"] = "blurry"

    # group bursts / near-duplicates (items are in time order)
    group = 0
    rep = None
    for it in items:
        if rep is not None:
            close = _hamming(it["hash"], rep["hash"])
            gap = abs(it["time"] - rep["time"])
            if close <= 6 or (close <= 14 and gap <= 20):
                it["group"] = group
                rep = it
                continue
        group += 1
        it["group"] = group
        rep = it

    best: dict[int, dict] = {}
    for it in items:
        if it["reason"]:
            continue
        b = best.get(it["group"])
        if b is None or it["score"] > b["score"]:
            best[it["group"]] = it
    for it in items:
        if not it["reason"] and best.get(it["group"]) is not it:
            it["reason"] = "similar to " + best[it["group"]]["id"]

    winners = sorted(best.values(), key=lambda x: x["time"])
    for it in _spread_pick(winners, max_keep):
        it["keep"] = True
    for it in winners:
        if not it["keep"]:
            it["reason"] = "lower score"
    if keep_all:   # the user already chose these: sort and score them, never reject
        for it in items:
            it["keep"], it["reason"] = True, ""
    for it in items:
        it.pop("hash", None)
        it.pop("sig", None)
    return items


def _spread_pick(cands: list[dict], n: int) -> list[dict]:
    """Take the top n by score while covering the whole shoot from start to end,
    so the first (dirty) and last (clean) moments both survive the cut."""
    if len(cands) <= n:
        return list(cands)
    buckets = min(n, 12)
    per = max(1, n // (buckets * 2))
    chosen: dict[str, dict] = {}
    size = len(cands) / buckets
    for b in range(buckets):
        chunk = cands[int(b * size): int((b + 1) * size)]
        for it in sorted(chunk, key=lambda x: -x["score"])[:per]:
            chosen[it["id"]] = it
    for it in sorted(cands, key=lambda x: -x["score"]):
        if len(chosen) >= n:
            break
        chosen.setdefault(it["id"], it)
    return list(chosen.values())


# ------------------------------------------------------------------- videos

def sample_video(path: Path, fps: int = SAMPLE_FPS, size: int = SAMPLE_SIZE):
    """Yield small RGB frames at a fixed rate (aspect is squashed - fine for metrics)."""
    cmd = [config.ffmpeg_exe(), "-hide_banner", "-nostdin", "-loglevel", "error",
           "-i", str(path), "-an", "-sn", "-dn",
           "-vf", f"fps={fps},scale={size}:{size}", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            **config._no_window())
    n = size * size * 3
    try:
        while True:
            buf = proc.stdout.read(n)
            if len(buf) < n:
                break
            yield np.frombuffer(buf, dtype=np.uint8).reshape(size, size, 3)
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        proc.kill() if proc.poll() is None else None
        proc.wait()


def _video_time(path: Path) -> float:
    p = subprocess.run([config.ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", **config._no_window())
    import re

    m = re.search(r"creation_time\s*:\s*(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", p.stderr)
    if m:
        try:
            utc = dt.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)
            return utc.timestamp()
        except Exception:
            pass
    return path.stat().st_mtime


def analyze_video(path: Path) -> dict:
    info = config.probe(path)
    sharp, luma, hi, lo, motion, cut = [], [], [], [], [], []
    prev_gray = None
    prev_hist = None
    for rgb in sample_video(path):
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        m = _frame_metrics(rgb)
        sharp.append(m["sharp"])
        luma.append(m["luma"])
        hi.append(m["hi_clip"])
        lo.append(m["lo_clip"])
        hist = cv2.calcHist([rgb], [0, 1, 2], None, [6, 6, 6], [0, 256] * 3).flatten()
        hist /= max(1.0, hist.sum())
        if prev_gray is None:
            motion.append(0.0)
            cut.append(0)
        else:
            motion.append(float(cv2.absdiff(gray, prev_gray).mean()) / 255.0)
            cut.append(1 if float(np.abs(hist - prev_hist).sum()) > 0.9 else 0)
        prev_gray, prev_hist = gray, hist
    dur = info["duration"] or len(sharp) / SAMPLE_FPS
    w, h = info["width"], info["height"]
    if abs(info.get("rotation", 0)) in (90, 270):
        w, h = h, w
    return {"duration": round(dur, 3), "w": w, "h": h, "fps": info["fps"], "hdr": info["hdr"],
            "has_audio": info["has_audio"], "time": _video_time(path),
            "sharp": sharp, "luma": luma, "hi": hi, "lo": lo, "motion": motion, "cut": cut}


def _motion_score(m: float) -> float:
    """Reward visible action, punish frozen shots and wild shaking."""
    if m < 0.004:
        return 0.15
    if m < 0.02:
        return 0.15 + 0.85 * (m - 0.004) / 0.016
    if m <= 0.10:
        return 1.0
    return float(max(0.1, 1.0 - (m - 0.10) / 0.15))


def make_video_thumb(path: Path, t: float, out: Path) -> bool:
    p = config.run_ffmpeg(["-ss", f"{max(0.0, t):.3f}", "-i", str(path), "-frames:v", "1",
                           "-vf", "scale=360:360:force_original_aspect_ratio=decrease",
                           "-q:v", "4", str(out)], timeout=120)
    return p.returncode == 0 and out.exists()


def cull_videos(videos: list[Path], pdir: Path, max_keep: int, progress, keep_all: bool = False) -> list[dict]:
    cache_path = pdir / "videos.json"
    cache = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    analyses: dict[str, dict] = {}
    for n, p in enumerate(videos):
        key = str(p)
        c = cache.get(key)
        if c and c.get("sig") == _sig(p):
            analyses[key] = c
        else:
            progress(f"Analyzing video {n + 1}/{len(videos)}: {p.name}", n / max(1, len(videos)))
            try:
                a = analyze_video(p)
                a["sig"] = _sig(p)
                analyses[key] = a
                cache[key] = a
                cache_path.write_text(json.dumps(cache), encoding="utf-8")
            except Exception:
                continue

    usable = [a for a in analyses.values() if a["sharp"]]
    if not usable:
        return []
    all_sharp = np.concatenate([np.asarray(a["sharp"]) for a in usable])
    ref = float(np.percentile(all_sharp, 90)) or 1.0

    ordered = sorted([p for p in videos if str(p) in analyses and analyses[str(p)]["sharp"]],
                     key=lambda p: (analyses[str(p)]["time"], p.name))
    segs: list[dict] = []
    win = int(WINDOW_S * SAMPLE_FPS)
    for vi, p in enumerate(ordered):
        a = analyses[str(p)]
        n = len(a["sharp"])
        sharp = np.clip(np.asarray(a["sharp"]) / ref, 0, 1) ** 0.5
        luma = np.asarray(a["luma"])
        motion = np.asarray(a["motion"])
        expo = np.array([_exposure_score({"hi_clip": a["hi"][i], "lo_clip": a["lo"][i],
                                          "luma": a["luma"][i]}) for i in range(n)])
        cuts = np.asarray(a["cut"])
        cands = []
        if n <= win + 2:
            cands.append((0, n))
        else:
            edge = 1 if n > win + 4 else 0  # skip the first/last quarter-second wobble
            for s in range(edge, n - win - edge + 1, 2):
                if cuts[s + 1: s + win].any():
                    continue
                cands.append((s, s + win))
            if not cands:
                cands.append((0, min(n, win)))
        scored = []
        for s, e in cands:
            mo = float(np.mean(motion[s + 1:e])) if e - s > 1 else 0.0
            sc = 0.5 * float(sharp[s:e].mean()) + 0.3 * _motion_score(mo) + 0.2 * float(expo[s:e].mean())
            scored.append((sc, s, e, mo))
        scored.sort(reverse=True)
        want = (int(min(12, max(1, round(a["duration"] / WINDOW_S)))) if keep_all
                else int(min(5, max(1, round(a["duration"] / 6.0)))))
        taken: list[tuple] = []
        for sc, s, e, mo in scored:
            if len(taken) >= want:
                break
            if any(not (e <= ts or s >= te) for _, ts, te, _ in taken):
                continue
            taken.append((sc, s, e, mo))
        taken.sort(key=lambda x: x[1])
        for k, (sc, s, e, mo) in enumerate(taken):
            start = s / SAMPLE_FPS
            end = min(a["duration"], e / SAMPLE_FPS)
            sid = f"V{vi + 1:02d}{chr(97 + k)}"
            thumb = "v_" + config.hashlib.sha1(f"{p}{start:.2f}".encode("utf-8")).hexdigest()[:14] + ".jpg"
            tp = pdir / "thumbs" / thumb
            if not tp.exists():
                make_video_thumb(p, (start + end) / 2, tp)
            reason = ""
            if float(luma[s:e].mean()) < 0.07:
                reason = "too dark"
            elif float(sharp[s:e].mean()) < 0.25:
                reason = "soft / out of focus"
            segs.append({
                "kind": "video", "id": sid, "path": str(p), "name": p.name, "thumb": thumb,
                "start": round(start, 3), "end": round(end, 3), "src_duration": a["duration"],
                "w": a["w"], "h": a["h"], "hdr": a["hdr"], "has_audio": a["has_audio"], "fps": a["fps"],
                "time": a["time"] + start, "luma": float(luma[s:e].mean()),
                "motion": round(mo, 4), "score": round(sc, 4), "video_index": vi,
                "keep": False, "reason": reason, "best_of_video": k == 0,
            })
        if taken:
            top = max((s for s in segs if s["video_index"] == vi), key=lambda x: x["score"])
            for s in segs:
                if s["video_index"] == vi:
                    s["best_of_video"] = s is top

    if keep_all:
        for s in segs:
            s["keep"], s["reason"] = True, ""
        return segs
    good = [s for s in segs if not s["reason"]]
    firsts = sorted([s for s in good if s["best_of_video"]], key=lambda x: -x["score"])[:max_keep]
    for s in firsts:
        s["keep"] = True
    room = max_keep - len(firsts)
    for s in sorted([s for s in good if not s["best_of_video"]], key=lambda x: -x["score"])[:max(0, room)]:
        s["keep"] = True
    for s in good:
        if not s["keep"]:
            s["reason"] = "lower score"
    return segs


# --------------------------------------------------------------------- main

def cull_folder(folder: str, max_photos: int, max_segments: int, progress, keep_all: bool = False) -> dict:
    folder_p = Path(folder)
    if not folder_p.is_dir():
        raise ValueError(f"Folder not found: {folder}")
    pdir = config.project_dir(folder_p)
    progress("Scanning folder", 0.0)
    photos, videos = scan_folder(folder_p)
    if not photos and not videos:
        raise ValueError("No photos or videos found in that folder.")
    p_items = cull_photos(photos, pdir, max_photos, lambda m, f: progress(m, 0.05 + 0.45 * f), keep_all)
    v_items = cull_videos(videos, pdir, max_segments, lambda m, f: progress(m, 0.5 + 0.48 * f), keep_all)
    items = sorted(p_items + v_items, key=lambda x: x["time"])
    t0 = items[0]["time"] if items else 0
    for it in items:
        it["minute"] = round((it["time"] - t0) / 60.0, 1)
    project = {
        "folder": str(folder_p), "items": items, "keep_all": keep_all,
        "stats": {"photos_found": len(photos), "videos_found": len(videos),
                  "photos_kept": sum(1 for i in p_items if i["keep"]),
                  "segments_found": len(v_items),
                  "segments_kept": sum(1 for i in v_items if i["keep"])},
    }
    (pdir / "project.json").write_text(json.dumps(project), encoding="utf-8")
    progress("Culling done", 1.0)
    return project


def load_project(folder: str) -> dict | None:
    f = config.project_dir(folder) / "project.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def save_project(project: dict) -> None:
    f = config.project_dir(project["folder"]) / "project.json"
    f.write_text(json.dumps(project), encoding="utf-8")
