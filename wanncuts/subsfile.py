"""Save subtitles (corrected lines, colors, sizes) to a file of their own, and put them back on a
new export of the video. The new export is transcribed only to find out where the words are now."""
from __future__ import annotations

import json
from difflib import SequenceMatcher
from pathlib import Path

SUFFIX = ".wcsubs.json"


def save(path: str | Path, cues: list[dict], words: list[dict], style: str, language: str) -> None:
    data = {"wanncuts_subs": 1, "style": style, "language": language, "cues": cues, "words": words}
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def load(path: str | Path) -> dict:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        if d["wanncuts_subs"] and d["cues"] and d["words"]:
            return d
    except Exception:
        pass
    raise ValueError(f"That is not a saved subtitles file (it ends with {SUFFIX}).")


def _norm(t: str) -> str:
    return "".join(ch for ch in t.lower() if ch.isalnum())


def _repeats(cues: list[dict], old: list[dict], new: list[dict], m: SequenceMatcher) -> list[dict]:
    """A passage used twice (a hook copied to the start) is matched only once: caption the other copy too."""
    used = {b + k for _, b, n in m.get_matching_blocks() if n >= 2 for k in range(n)}
    out: list[dict] = []
    j = 0
    while j < len(new):
        if j in used:
            j += 1
            continue
        end = j
        while end < len(new) and end not in used:
            end += 1
        a, b, n = m.find_longest_match(0, len(old), j, end)
        if n < 4:   # a few common words repeat by chance
            j += 1
            continue
        moved = new[b]["t0"] - old[a]["t0"]
        for c in cues:
            mine = [i for i, w in enumerate(old) if c["start"] - 0.05 <= (w["t0"] + w["t1"]) / 2 < c["end"]]
            if mine and a <= mine[0] and mine[-1] < a + n:
                out.append({**c, "start": round(max(0.0, c["start"] + moved), 3), "end": round(c["end"] + moved, 3)})
        j = b + n
    return out


def retime(cues: list[dict], old: list[dict], new: list[dict]) -> list[dict]:
    """Move each line to where its words are in the new video. Lines of a removed passage are dropped."""
    m = SequenceMatcher(None, [_norm(w["text"]) for w in old], [_norm(w["text"]) for w in new], autojunk=False)
    at: dict[int, float] = {}   # old word number -> how far it moved, in seconds
    for a, b, n in m.get_matching_blocks():
        if n >= 2 or n == len(old):   # one lone word matching is often chance
            for k in range(n):
                at[a + k] = new[b + k]["t0"] - old[a + k]["t0"]
    if not at:
        return []
    out: list[dict] = _repeats(cues, old, new, m)
    for c in cues:
        mid = [(w["t0"] + w["t1"]) / 2 for w in old]
        mine = [i for i, t in enumerate(mid) if c["start"] - 0.05 <= t < c["end"]]
        if not mine:   # typed by hand where nothing was heard: go by the closest word
            mine = [min(range(len(old)), key=lambda i: abs(mid[i] - c["start"]))]
        hit = [i for i in mine if i in at]
        if hit:
            first, last = at[hit[0]], at[hit[-1]]
        else:   # heard differently this time: keep it if the words around it moved together
            before = [i for i in at if i < mine[0]]
            after = [i for i in at if i > mine[-1]]
            # time taken out around it: the passage was cut, so the line goes. Time added (a longer
            # pause) takes nothing away, so the line stays and follows the closest words.
            if before and after and at[max(before)] - at[min(after)] > 0.3:
                continue
            left = c["start"] - old[max(before)]["t1"] if before else float("inf")
            right = old[min(after)]["t0"] - c["end"] if after else float("inf")
            first = last = at[max(before)] if left < right else at[min(after)]
        start, end = max(0.0, c["start"] + first), c["end"] + last
        if end - start >= 0.1:
            out.append({**c, "start": round(start, 3), "end": round(end, 3)})
    out.sort(key=lambda c: c["start"])
    for a, b in zip(out, out[1:]):
        a["end"] = max(a["start"] + 0.05, min(a["end"], b["start"]))
    return out
