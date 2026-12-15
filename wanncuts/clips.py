"""Clips: pick the moments of a long video that fit a campaign's rules, then cut them as vertical clips.

Separate from the editing tools. Claude only sees the transcript and the rules (no images).
"""
from __future__ import annotations

import bisect
import re

DEFAULT_MIN, DEFAULT_MAX = 15.0, 60.0


def parse_length_limits(rules: str) -> tuple[float, float]:
    """Min and max clip length in seconds, read from the rules text (default 15-60 s)."""
    lo, hi = DEFAULT_MIN, DEFAULT_MAX
    text = (rules or "").lower()
    unit = r"\s*(?:s|sec|secs|second|seconds)\b"
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)" + unit, text)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        return (min(a, b), max(a, b))
    m = re.search(r"(?:under|below|less than|max(?:imum)?(?: of)?|up to|no (?:longer|more) than)\s*(\d+(?:\.\d+)?)" + unit, text)
    if m:
        hi = float(m.group(1))
        lo = min(lo, hi)
    m = re.search(r"(?:at least|minimum(?: of)?|min\.?|over|longer than|more than)\s*(\d+(?:\.\d+)?)" + unit, text)
    if m:
        lo = float(m.group(1))
        hi = max(hi, lo)
    return (lo, hi)


def snap_clip(start: float, end: float, words: list[dict], duration: float, lo: float, hi: float):
    """Move a proposed clip onto word boundaries (never cutting a word) and check its length."""
    start, end = max(0.0, float(start)), min(float(duration), float(end))
    if words:
        starts = sorted(w["t0"] for w in words)
        ends = sorted(w["t1"] for w in words)
        i = bisect.bisect_right(starts, start + 0.05) - 1       # last word start at or before the start
        if i >= 0:
            start = starts[i]
        j = bisect.bisect_left(ends, end - 0.05)                # first word end at or after the end
        if j < len(ends):
            end = min(ends[j], float(duration))
    length = end - start
    if length < lo - 1e-6 or length > hi + 1e-6:
        return None
    return round(start, 3), round(end, 3)


def clean_picks(picks: list[dict], words: list[dict], duration: float, lo: float, hi: float,
                limit: int | None) -> list[dict]:
    """Snap every pick, drop the unusable and overlapping ones (higher score wins), sort by time."""
    good = []
    for p in picks:
        try:
            r = snap_clip(p["start"], p["end"], words, duration, lo, hi)
        except (KeyError, TypeError, ValueError):
            continue
        if r:
            good.append({**p, "start": r[0], "end": r[1], "score": float(p.get("score") or 0)})
    kept: list[dict] = []
    for p in sorted(good, key=lambda c: -c["score"]):
        if all(p["end"] <= k["start"] or p["start"] >= k["end"] for k in kept):
            kept.append(p)
    if limit:
        kept = kept[:limit]
    return sorted(kept, key=lambda c: c["start"])


# ---- finding clips ----
PICK_TOOL = {
    "name": "pick_clips",
    "description": "Return the moments of the video that make the best clips under the campaign rules.",
    "input_schema": {"type": "object", "properties": {"clips": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "start": {"type": "number", "description": "Start in seconds, at the start of a spoken phrase."},
            "end": {"type": "number", "description": "End in seconds, at the end of a spoken phrase."},
            "title": {"type": "string", "description": "Short title, max 8 words."},
            "reason": {"type": "string", "description": "One sentence: why this moment works as a clip."},
            "rules_check": {"type": "string", "description": "Which campaign rules this clip meets, in a short line."},
            "score": {"type": "number", "description": "1 to 10, how strong the clip is."}},
        "required": ["start", "end", "title", "reason", "score"]}}}, "required": ["clips"]},
}

SYSTEM = """You pick clips for short-form platforms (TikTok, Reels, Shorts) from the timed transcript of a long video.
Each clip must be a self-contained moment that makes sense without the rest of the video: a clear hook in the first
seconds, one idea, and a natural ending. Start and end on the boundaries of spoken phrases, never mid-sentence.
Obey every campaign rule you are given; skip a moment rather than break a rule. Clips must not overlap.
Call pick_clips exactly once."""


def fetch_video(src: str, progress) -> str:
    """A local file path as-is, or a link downloaded with yt-dlp (best effort)."""
    from pathlib import Path
    src = (src or "").strip().strip('"')
    if src and Path(src).is_file():
        return src
    if not re.match(r"^https?://", src, re.I):
        raise ValueError("Choose a video file, or paste a link. If a link fails, save the video and pick the file.")
    from . import config
    try:
        import yt_dlp  # type: ignore
    except Exception as e:  # pragma: no cover
        raise ValueError("Link download needs yt-dlp. You can also save the video yourself and pick the file.") from e
    dest = config.WORK_DIR / "downloads"
    dest.mkdir(parents=True, exist_ok=True)
    progress("Downloading the video", 0.02)
    opts = {"outtmpl": str(dest / "%(title).60s_%(id)s.%(ext)s"), "format": "mp4/best", "quiet": True,
            "noplaylist": True, "restrictfilenames": True, "ffmpeg_location": config.ffmpeg_exe()}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(src, download=True)
            return str(Path(ydl.prepare_filename(info)))
    except Exception as e:
        raise ValueError("Could not download that link (the site may block downloads or need a login). "
                         "Please save the video to your PC and choose the file instead.") from e


def _stamp(t: float) -> str:
    return f"{int(t) // 60:02d}:{t % 60:04.1f}"


def find_clips(video: str, rules: str, count: int | None, language: str, feedback: str, api_key: str,
               model: str, progress) -> dict:
    """Transcribe the video, ask Claude for clips that fit the rules, snap them to word boundaries."""
    from pathlib import Path
    from . import planner, speech, subtitles
    if not api_key:
        raise ValueError("Clips needs your Claude API key. Add it in Settings (top right).")
    if not Path(video).is_file():
        raise ValueError("The video was not found: " + str(video))
    tr = subtitles.transcribe(video, language, "tiktok", "better", lambda m, f: progress(m, 0.6 * f))
    words, duration = tr["words"], float(tr["duration"])
    lo, hi = parse_length_limits(rules)
    lines = "\n".join(f"[{_stamp(p['start'])}] ({p['start']:.1f}-{p['end']:.1f}s) {p['text']}"
                      for p in speech.phrases(words))
    ask = (f"CAMPAIGN RULES (follow every one):\n{rules.strip() or '(none given)'}\n\n"
           f"Clip length: between {lo:g} and {hi:g} seconds.\n"
           f"How many: {count if count else 'every strong moment you find, best first, up to 15'}.\n"
           + (f"The user asks for this change in the picks: {feedback.strip()}\n" if (feedback or "").strip() else "")
           + f"\nTIMED TRANSCRIPT (video is {duration:.0f}s long):\n{lines}")
    progress("Choosing the clips with Claude", 0.65)
    out = planner.call_claude(api_key, model, [{"type": "text", "text": ask}], tool=PICK_TOOL, system=SYSTEM)
    picks = clean_picks(out.get("clips") or [], words, duration, lo, hi, count)
    if not picks:
        raise ValueError("No clips matched the rules and the length limits. Try different rules or another video.")
    for k, c in enumerate(picks, 1):
        c.update(id=f"C{k:02d}", keep=True, title=str(c.get("title") or f"Clip {k}"),
                 reason=str(c.get("reason") or ""), rules_check=str(c.get("rules_check") or ""))
    progress(f"Found {len(picks)} clips", 1.0)
    return {"video": video, "duration": duration, "language": language, "rules": rules, "words": words,
            "clips": picks}
