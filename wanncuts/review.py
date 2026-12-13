"""Client review links: upload a version to the review page on the user's site (wann.ca/review/<id>)
and read back the client's comments. One link per project; each new version is added to it."""
from __future__ import annotations

import json
import secrets
from pathlib import Path

import requests

from . import config

MAX_UPLOAD = 90 * 1024 * 1024        # the site accepts up to 100 MB per request
MAP_FILE = config.WORK_DIR / "reviews.json"


def _map() -> dict:
    try:
        return json.loads(MAP_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def link_id(base: str, name: str, create: bool = True) -> str:
    key = f"{Path(base).resolve()}|{name.lower()}"
    m = _map()
    if key not in m and create:
        m[key] = secrets.token_urlsafe(9).replace("-", "x").replace("_", "z")
        config.WORK_DIR.mkdir(exist_ok=True)
        MAP_FILE.write_text(json.dumps(m, indent=1), encoding="utf-8")
    return m.get(key, "")


def site() -> tuple[str, str]:
    cfg = config.load_config()
    url = str(cfg.get("review_site") or "").strip().rstrip("/")
    key = str(cfg.get("review_key") or "").strip()
    if not url or not key:
        raise ValueError("Set up client review links first: Settings → Client review links (site address and key).")
    if not url.startswith("http"):
        url = "https://" + url
    return url, key


def review_copy(video: str, duration: float, out_dir: Path, progress) -> Path:
    """The video itself if it is small enough, else a lighter copy for streaming (same look, lower bitrate)."""
    src = Path(video)
    if src.stat().st_size <= MAX_UPLOAD:
        return src
    kbps = int(max(1500, min(8000, (MAX_UPLOAD * 8 / 1000) / max(1.0, duration) * 0.85 - 160)))
    out = out_dir / "_review_copy.mp4"
    config.run_ffmpeg_progress(["-i", str(src), "-vf", "scale='if(gt(iw,ih),min(1920,iw),-2)':'if(gt(iw,ih),-2,min(1920,ih))'",
                                "-c:v", "libx264", "-preset", "fast", "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.3)}k",
                                "-bufsize", f"{kbps * 2}k", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
                                "-movflags", "+faststart", str(out)],
                               duration, lambda f: progress("Making a lighter copy for streaming", 0.05 + 0.45 * f),
                               "Review copy")
    return out


def upload(link: str, n: int, path: Path, title: str, label: str, duration: float, progress) -> dict:
    url, key = site()
    size = path.stat().st_size
    sent = [0]

    class Reader:   # file wrapper that reports upload progress
        def __init__(self, f):
            self.f = f

        def read(self, k=-1):
            b = self.f.read(1 << 20 if k is None or k < 0 else k)
            before = sent[0] >> 20
            sent[0] += len(b)
            if sent[0] >> 20 != before or not b:
                progress(f"Uploading to {url.split('//')[-1]} ({sent[0] >> 20} / {size >> 20} MB)",
                         0.5 + 0.48 * sent[0] / max(1, size))
            return b

        def __len__(self):
            return size

    with open(path, "rb") as f:
        r = requests.put(f"{url}/api/review/{link}/video/{n}",
                         params={"title": title, "label": label, "duration": f"{duration:.2f}"},
                         data=Reader(f), timeout=(20, 900),
                         headers={"Authorization": f"Bearer {key}", "Content-Type": "video/mp4",
                                  "Content-Length": str(size)})
    if r.status_code == 401:
        raise ValueError("The site refused the key. Check that the key in WannCuts Settings is the same as WANNCUTS_KEY in Cloudflare.")
    if r.status_code == 503:
        raise ValueError("The review storage is not connected on the site yet (R2 binding REVIEW_BUCKET).")
    if r.status_code == 404:
        raise ValueError("The site has no review page yet. Deploy the review-links update of the site first.")
    if r.status_code >= 400:
        raise ValueError(f"Upload failed ({r.status_code}): {r.text[:200]}")
    return {"url": f"{url}/review/{link}", "id": link, "n": n}


def fetch(link: str) -> dict:
    url, _ = site()
    r = requests.get(f"{url}/api/review/{link}", timeout=20)
    if r.status_code == 404:
        return {}
    r.raise_for_status()
    return r.json()


def resolve(link: str, cid: str, done: bool) -> None:
    url, key = site()
    requests.post(f"{url}/api/review/{link}/resolve", json={"cid": cid, "done": done}, timeout=20,
                  headers={"Authorization": f"Bearer {key}"}).raise_for_status()
