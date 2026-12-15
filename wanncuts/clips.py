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
