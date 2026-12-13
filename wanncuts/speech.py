"""Speech analyzer: what is said in the videos becomes part of the edit.

During the cull every video with sound is transcribed once (cached), then split into phrases at the
pauses, with filler words ("euh", "um"...) trimmed off the ends. Each phrase becomes a candidate
("S01", "S02"...) that Claude can place in the edit, with B-roll cutaways over the voice.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import config

FILLER = {"euh", "euhm", "heu", "hum", "hmm", "mm", "um", "uh", "uhm", "erm", "ben", "bah", "genre", "tsé",
          "fait", "là", "so", "like", "okay", "ok", "bon", "donc", "pis", "puis", "alors", "anyway"}
STRONG_FILLER = {"euh", "euhm", "heu", "hum", "hmm", "mm", "um", "uh", "uhm", "erm"}
MAX_PHRASES = 160


def _clean(t: str) -> str:
    return re.sub(r"[^\w'’-]", "", t.lower()).replace("’", "'")


def transcribe_file(path: str, lang: str, cache: Path, progress=None) -> list[dict]:
    """Word timings for one video (cached by file path, size and date)."""
    p = Path(path)
    key = hashlib.sha1(f"{p.resolve()}|{p.stat().st_size}|{int(p.stat().st_mtime)}|{lang}".encode()).hexdigest()[:16]
    f = cache / f"speech_{key}.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            pass
    from . import subtitles
    audio = subtitles._audio16k(str(p))
    words: list[dict] = []
    if len(audio) >= 16000 * 0.6:
        model = subtitles._load_model("better")
        segs, _ = model.transcribe(audio, language=lang if lang in subtitles.LANGS else None,
                                   word_timestamps=True, vad_filter=True)
        for seg in segs:
            for w in (seg.words or []):
                t = (w.word or "").strip()
                if t and (w.probability or 1.0) > 0.15:
                    words.append({"t0": round(float(w.start), 3), "t1": round(float(w.end), 3), "text": t})
    try:
        f.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return words


def phrases(words: list[dict], gap: float = 0.38, max_len: float = 7.0) -> list[dict]:
    """Split at pauses (and at sentence ends when long), trim filler from the ends."""
    out, cur = [], []

    def flush():
        nonlocal cur
        ws = list(cur)
        cur = []
        while ws and _clean(ws[0]["text"]) in FILLER:
            ws.pop(0)
        while ws and _clean(ws[-1]["text"]) in FILLER:
            ws.pop()
        ws = [w for w in ws if _clean(w["text"]) not in STRONG_FILLER] or ws
        if not ws:
            return
        text = " ".join(w["text"] for w in ws).strip()
        dur = ws[-1]["t1"] - ws[0]["t0"]
        if len(_clean(text)) < 3 or dur < 0.5:
            return
        out.append({"start": ws[0]["t0"], "end": ws[-1]["t1"], "text": text, "words": ws})

    for w in words:
        if cur:
            pause = w["t0"] - cur[-1]["t1"]
            long_enough = cur[-1]["t1"] - cur[0]["t0"]
            sentence_end = cur[-1]["text"].rstrip().endswith((".", "!", "?"))
            if pause > gap or long_enough > max_len or (sentence_end and long_enough > 2.5 and pause > 0.12):
                flush()
        cur.append(w)
    flush()
    return out


def _thumb(path: str, t: float, out: Path) -> bool:
    if out.exists():
        return True
    p = config.run_ffmpeg(["-ss", f"{max(0.0, t):.3f}", "-i", path, "-frames:v", "1",
                           "-vf", "scale=360:360:force_original_aspect_ratio=decrease", "-q:v", "4", str(out)],
                          timeout=120)
    return p.returncode == 0 and out.exists()


def add_speech_items(project: dict, lang: str, progress) -> dict:
    """Transcribe the videos of a culled project and add their phrases as speech candidates."""
    pdir = config.project_dir(project["folder"])
    thumbs = pdir / "thumbs"
    project["items"] = [i for i in project["items"] if not i.get("speech")]
    vids, seen = [], set()
    for it in project["items"]:
        if it["kind"] == "video" and it.get("has_audio") and it["path"] not in seen:
            seen.add(it["path"])
            vids.append(it)
    found = []
    for k, it in enumerate(vids):
        progress(f"Listening to the videos ({k + 1}/{len(vids)}): {it['name']}", 0.02 + 0.9 * k / max(1, len(vids)))
        try:
            words = transcribe_file(it["path"], lang, pdir)
        except Exception as e:   # one bad file should not stop the cull
            print("speech:", it["path"], e)
            continue
        for ph in phrases(words):
            found.append((it, ph))
    found.sort(key=lambda x: (x[0].get("time", 0), x[1]["start"]))
    # keep the longest, most content-rich phrases when there are too many
    if len(found) > MAX_PHRASES:
        keep = set(id(x) for x in sorted(found, key=lambda x: -len(x[1]["words"]))[:MAX_PHRASES])
        found = [x for x in found if id(x) in keep]
    items = []
    for it, ph in found:
        sid = f"S{len(items) + 1:02d}"
        pad0, pad1 = 0.12, 0.2
        start = max(0.0, ph["start"] - pad0)
        end = min(float(it.get("src_duration") or ph["end"] + pad1), ph["end"] + pad1)
        if end - start < 0.45:   # cut off by the end of the clip
            continue
        th = f"s_{hashlib.sha1((it['path'] + str(round(start, 2))).encode()).hexdigest()[:14]}.jpg"
        _thumb(it["path"], (start + end) / 2, thumbs / th)
        items.append({"id": sid, "kind": "video", "speech": True, "path": it["path"], "name": it["name"],
                      "thumb": th, "start": round(start, 3), "end": round(end, 3),
                      "src_duration": it.get("src_duration"), "fps": it.get("fps"), "hdr": it.get("hdr", False),
                      "has_audio": True, "w": it.get("w"), "h": it.get("h"), "luma": it.get("luma", 0.45),
                      "time": it.get("time", 0) - it.get("start", 0) + start,
                      "minute": round(float(it.get("minute") or 0) + (start - it.get("start", 0)) / 60, 1),
                      "score": 1.0,
                      "keep": True, "reason": "", "text": ph["text"], "tag": ph["text"][:60],
                      "source_id": it["id"]})
    project["items"] += items
    project["speech_lang"] = lang
    project["stats"]["speech_phrases"] = len(items)
    progress(f"Found {len(items)} spoken phrases", 1.0)
    return project
