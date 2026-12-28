"""Paths, settings and small shared helpers."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
WORK_DIR = APP_DIR / "workspace"
CONFIG_PATH = APP_DIR / "config.json"
FONT_PATH = APP_DIR / "fonts" / "Anton-Regular.ttf"

PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".mts", ".m2ts", ".webm", ".mxf"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
OUTPUT_DIRNAME = "WannCuts_output"

ASPECTS = {
    "9:16": (1080, 1920),
    "4:5": (1080, 1350),
    "1:1": (1080, 1080),
    "16:9": (1920, 1080),
}
FPS = 30

MODELS = ["claude-sonnet-5-6", "claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"]

DEFAULT_CONFIG = {
    "api_key": "",
    "model": MODELS[0],
    "max_photos": 60,
    "max_segments": 60,
    "last_folder": "",
    "spent_usd": 0.0,
    "encoder": "auto",
    "review_site": "",   # e.g. https://wann.ca (client review links)
    "review_key": "",   # auto = graphics card when it works, cpu = always the processor
}

_lock = threading.Lock()


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
    env_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if env_key and not cfg.get("api_key"):
        cfg["api_key"] = env_key
    return cfg


def save_config(update: dict) -> dict:
    with _lock:
        cfg = load_config()
        for k, v in update.items():
            if k in DEFAULT_CONFIG:
                cfg[k] = v
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        return cfg


def project_dir(folder: str | Path) -> Path:
    """Cache folder for one source folder (thumbnails, analysis)."""
    key = hashlib.sha1(str(Path(folder).resolve()).lower().encode("utf-8")).hexdigest()[:12]
    d = WORK_DIR / key
    (d / "thumbs").mkdir(parents=True, exist_ok=True)
    return d


_ffmpeg_cache: str | None = None
_filters_cache: set[str] | None = None


def ffmpeg_exe() -> str:
    global _ffmpeg_cache
    if _ffmpeg_cache:
        return _ffmpeg_cache
    own = APP_DIR / "ffmpeg" / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if own.exists():   # a full build downloaded from Settings (has the graphics card encoders)
        _ffmpeg_cache = str(own)
        return _ffmpeg_cache
    try:
        import imageio_ffmpeg

        _ffmpeg_cache = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        _ffmpeg_cache = "ffmpeg"
    return _ffmpeg_cache


def _no_window() -> dict:
    """Stop console windows flashing up on Windows for every ffmpeg call."""
    if sys.platform == "win32":
        return {"creationflags": 0x08000000}  # CREATE_NO_WINDOW
    return {}


def run_ffmpeg(args: list[str], timeout: int | None = None, cwd: str | None = None) -> subprocess.CompletedProcess:
    cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-y"] + [str(a) for a in args]
    p = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, cwd=cwd, **_no_window(),
    )
    if p.returncode != 0:
        alt = _cpu_swap(args)
        if alt is not None:   # the graphics card refused this job: redo it on the processor, and stop using it
            _gpu["failed"] = True
            print("GPU encoding failed, switching to the processor:", "\n".join(p.stderr.splitlines()[-4:]))
            return run_ffmpeg(alt, timeout=timeout, cwd=cwd)
    return p


def run_ffmpeg_checked(args: list[str], what: str = "ffmpeg", timeout: int | None = None,
                       cwd: str | None = None) -> None:
    p = run_ffmpeg(args, timeout=timeout, cwd=cwd)
    if p.returncode != 0:
        tail = "\n".join(p.stderr.strip().splitlines()[-12:])
        raise RuntimeError(f"{what} failed:\n{tail}")


def run_ffmpeg_progress(args: list[str], total: float, on_progress, what: str = "ffmpeg") -> None:
    """Run a long ffmpeg job, reporting how far it is (0-1) from ffmpeg's own time counter."""
    cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-y"] + [str(a) for a in args]
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **_no_window())
    tail = b""
    while True:
        chunk = os.read(p.stderr.fileno(), 4096)
        if not chunk:
            break
        tail = (tail + chunk)[-6000:]
        m = re.findall(rb"time=(\d+):(\d+):([\d.]+)", tail)
        if m and total > 0:
            h, mi, sec = m[-1]
            on_progress(min(1.0, (int(h) * 3600 + int(mi) * 60 + float(sec)) / total))
    if p.wait() != 0:
        alt = _cpu_swap(args)
        if alt is not None:
            _gpu["failed"] = True
            return run_ffmpeg_progress(alt, total, on_progress, what)
        lines = [l for l in tail.decode("utf-8", "replace").replace("\r", "\n").splitlines() if l.strip()]
        raise RuntimeError(f"{what} failed:\n" + "\n".join(lines[-10:]))


def ffmpeg_filters() -> set[str]:
    global _filters_cache
    if _filters_cache is None:
        p = subprocess.run(
            [ffmpeg_exe(), "-hide_banner", "-filters"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", **_no_window(),
        )
        names = set()
        for line in p.stdout.splitlines():
            m = re.match(r"\s*[T.][S.][C.]\s+(\S+)\s", line)
            if m:
                names.add(m.group(1))
        _filters_cache = names
    return _filters_cache


def probe(path: str | Path) -> dict:
    """Light metadata read by parsing `ffmpeg -i` (the bundled ffmpeg has no ffprobe)."""
    p = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True,
        encoding="utf-8", errors="replace", **_no_window(),
    )
    err = p.stderr
    info = {"duration": 0.0, "has_audio": False, "has_video": False, "hdr": False,
            "width": 0, "height": 0, "fps": 0.0, "rotation": 0, "vcodec": ""}
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    for line in err.splitlines():
        if "Stream #" in line and "Video:" in line and not info["has_video"]:
            info["has_video"] = True
            m = re.search(r"Video:\s*([A-Za-z0-9_]+)", line)
            if m:
                info["vcodec"] = m.group(1).lower()
            m = re.search(r",\s*(\d{2,5})x(\d{2,5})", line)
            if m:
                info["width"], info["height"] = int(m.group(1)), int(m.group(2))
            m = re.search(r"([\d.]+)\s*fps", line)
            if m:
                info["fps"] = float(m.group(1))
            low = line.lower()
            if "arib-std-b67" in low or "smpte2084" in low:
                info["hdr"] = True
        elif "Stream #" in line and "Audio:" in line:
            info["has_audio"] = True
        m = re.search(r"rotation of (-?[\d.]+) degrees", line)
        if m:
            info["rotation"] = int(round(float(m.group(1))))
    return info


GPU_CODECS = ("h264_amf", "h264_nvenc", "h264_qsv")
_gpu = {"probed": False, "codec": None, "failed": False}


def _cpu_enc(mr: int) -> list[str]:
    return ["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-maxrate", f"{mr}M", "-bufsize", f"{2 * mr}M",
            "-profile:v", "high", "-pix_fmt", "yuv420p"]


def _gpu_enc(codec: str, mr: int) -> list[str]:
    rate = ["-b:v", f"{max(4, int(mr * 0.85))}M", "-maxrate", f"{mr}M", "-bufsize", f"{2 * mr}M"]
    if codec == "h264_amf":
        return ["-c:v", codec, "-quality", "quality", "-rc", "vbr_peak", *rate, "-profile:v", "high",
                "-pix_fmt", "yuv420p"]
    if codec == "h264_nvenc":
        return ["-c:v", codec, "-preset", "p5", "-rc", "vbr", "-cq", "21", *rate, "-profile:v", "high",
                "-pix_fmt", "yuv420p"]
    return ["-c:v", codec, "-preset", "medium", *rate, "-pix_fmt", "nv12"]


def gpu_codec() -> str | None:
    """The graphics card's H.264 encoder if ffmpeg has one AND it really works on this PC (tested once)."""
    if _gpu["failed"]:
        return None
    if not _gpu["probed"]:
        _gpu["probed"] = True
        try:
            enc = subprocess.run([ffmpeg_exe(), "-hide_banner", "-encoders"], capture_output=True, text=True,
                                 timeout=30, **_no_window()).stdout
        except Exception:
            enc = ""
        for codec in GPU_CODECS:
            if f" {codec} " not in enc:
                continue
            t = subprocess.run([ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", "-f", "lavfi", "-i",
                                "color=c=gray:s=640x360:r=30:d=0.5", *_gpu_enc(codec, 8), "-f", "null", "-"],
                               capture_output=True, timeout=60, **_no_window())
            if t.returncode == 0:
                _gpu["codec"] = codec
                break
    return _gpu["codec"]


def gpu_status() -> dict:
    c = gpu_codec()
    names = {"h264_amf": "AMD graphics card (AMF)", "h264_nvenc": "NVIDIA graphics card (NVENC)",
             "h264_qsv": "Intel graphics (Quick Sync)"}
    return {"available": bool(c), "name": names.get(c, ""), "failed": _gpu["failed"],
            "custom_ffmpeg": Path(ffmpeg_exe()).parent.parent == APP_DIR / "ffmpeg"}


def video_enc(w: int, h: int) -> list[str]:
    """H.264 settings that look clean but stay a sane size and play smoothly.
    About 14 Mbit/s at 1080p (Instagram/TikTok quality), scaled with the pixel count.
    Uses the graphics card's encoder when there is a working one (much faster), else the processor."""
    mr = max(8, min(40, round(14 * (w * h) / (1920 * 1080))))
    if load_config().get("encoder", "auto") != "cpu":
        c = gpu_codec()
        if c:
            return _gpu_enc(c, mr)
    return _cpu_enc(mr)


def _cpu_swap(args: list[str]) -> list[str] | None:
    """Replace a graphics-card encoder block in ffmpeg arguments by the processor one."""
    a = [str(x) for x in args]
    for i in range(len(a) - 1):
        if a[i] == "-c:v" and a[i + 1] in GPU_CODECS:
            j = a.index("-pix_fmt", i) + 2
            mr = int(a[a.index("-maxrate", i) + 1].rstrip("M"))
            return a[:i] + _cpu_enc(mr) + a[j:]
    return None


def fit_long_side(w: int, h: int, limit: int = 1920) -> tuple[int, int]:
    """Shrink (never enlarge) so the long side is at most `limit`, keeping even sizes."""
    s = min(1.0, limit / max(w, h))
    return int(round(w * s / 2)) * 2, int(round(h * s / 2)) * 2


def detect_bars(src, duration: float) -> tuple[int, int, int, int] | None:
    """Find black bars baked into the picture (e.g. a vertical video exported on a 16:9 timeline).
    Returns (w, h, x, y) of the real picture, or None when there are no big bars."""
    import re as _re
    boxes = []
    for frac in (0.15, 0.5, 0.85):
        t = max(0.0, duration * frac - 0.5)
        r = run_ffmpeg(["-ss", f"{t:.2f}", "-t", "1.2", "-i", str(src), "-an", "-vf",
                        "cropdetect=limit=24:round=2:reset=0", "-f", "null", "-"], timeout=120)
        found = _re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", r.stderr or "")
        if found:
            boxes.append(tuple(int(v) for v in found[-1]))
    if not boxes:
        return None
    info = probe(src)
    W, H = info["width"], info["height"]
    if abs(info.get("rotation", 0)) in (90, 270):
        W, H = H, W
    x0 = min(b[2] for b in boxes)
    y0 = min(b[3] for b in boxes)
    x1 = max(b[2] + b[0] for b in boxes)
    y1 = max(b[3] + b[1] for b in boxes)
    w, h = (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2
    area = (w * h) / float(W * H)
    if w <= 0 or h <= 0 or area > 0.85 or area < 0.15:
        return None
    return w, h, x0 // 2 * 2, y0 // 2 * 2


# $ per million tokens (input, output). Haiku 5.5 is cheaper for prompts up to 100k tokens.
PRICES = {"claude-sonnet-5-6": (2.0, 10.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5-5": (4.0, 20.0), "claude-fable-5-2": (8.0, 40.0)}


def call_cost(model: str, tin: int, tout: int) -> float | None:
    if model == "claude-haiku-5-5":
        pi, po = (0.10, 0.50) if tin <= 100_000 else (0.50, 2.50)
    elif model in PRICES:
        pi, po = PRICES[model]
    else:
        return None
    return (tin * pi + tout * po) / 1_000_000
