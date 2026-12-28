"""Client review links: upload a version to the review page on the user's site (wann.ca/review/<id>)
and read back the client's comments. One link per project; each new version is added to it."""
from __future__ import annotations

import hashlib
import hmac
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


def private_url(link: str) -> str:
    """Opened once on the editor's own phone, it lets that phone see the private notes on every
    client link afterwards. Never give it to a client."""
    url, key = site()
    token = hmac.new(key.encode(), b"private", hashlib.sha256).hexdigest()[:32]
    return f"{url}/review/{link}#moi={token}"


def private_notes(link: str) -> list[dict]:
    url, key = site()
    r = requests.get(f"{url}/api/review/{link}/private", timeout=10, headers={"Authorization": f"Bearer {key}"})
    r.raise_for_status()
    return r.json().get("notes") or []


def playable_as_is(path: Path, info: dict, max_bytes: int = MAX_UPLOAD) -> bool:
    """True when browsers can stream the file as it is: H.264 in an .mp4, small enough for the site."""
    return (Path(path).suffix.lower() in (".mp4", ".m4v") and info.get("vcodec") == "h264"
            and Path(path).stat().st_size <= max_bytes)


def review_copy(video: str, duration: float, out_dir: Path, progress, force: bool = False) -> Path:
    """The video itself if it is small enough, else a lighter copy for streaming (same look, lower bitrate)."""
    src = Path(video)
    if not force and src.stat().st_size <= MAX_UPLOAD:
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


def upload(link: str, n: int, path: Path, title: str, label: str, duration: float, progress,
           note: str = "") -> dict:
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
                         params={"title": title, "label": label, "duration": f"{duration:.2f}",
                                 **({"note": note[:500]} if note else {})},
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


def send_file(video: str, name: str, progress) -> dict:
    """Send any video file (for example a DaVinci export) to the client's review link as the next version.
    The file is uploaded exactly as it is when browsers can play it; otherwise a streaming copy is made for
    the page. Either way the original is never changed."""
    name = (name or "").strip()
    if not name:
        raise ValueError("Type a name for the client or the project (it names the review link).")
    src = Path(video or "")
    if not src.is_file():
        raise ValueError("That video file was not found.")
    info = config.probe(src)
    if not info.get("has_video"):
        raise ValueError("That file has no video in it.")
    site()
    link = link_id(str(src.parent), name)
    try:
        existing = (fetch(link) or {}).get("versions") or []
    except Exception as e:
        raise ValueError(f"Could not reach the review page: {e}")
    n = max([int(v.get("n", 0)) for v in existing] + [0]) + 1
    dur = float(info.get("duration") or 0)
    progress("Preparing the video", 0.03)
    transcoded = not playable_as_is(src, info)
    path, tmp_dir = src, None
    if transcoded:
        tmp_dir = config.WORK_DIR / "review_tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        path = review_copy(str(src), dur, tmp_dir, progress, force=True)
    try:
        res = upload(link, n, path, name, f"Version {n}", dur, progress)
    finally:
        if transcoded and Path(path) != src:
            Path(path).unlink(missing_ok=True)
    return {**res, "transcoded": transcoded, "name": name}
