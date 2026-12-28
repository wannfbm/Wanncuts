"""Subtitles: transcribe speech on this PC with Whisper, let the user fix the text,
then burn the captions into the video (and save an .srt next to it)."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import numpy as np

from . import config

MODELS = {"fast": "small", "better": "medium"}
LANGS = {"fr", "en", "es", "de", "it", "pt"}
_model_cache: dict = {}


def _load_model(quality: str):
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as e:
        raise RuntimeError("Subtitles need the speech-to-text component (faster-whisper). "
                           "Run install.bat again to add it.") from e
    name = MODELS.get(quality, "small")
    if name not in _model_cache:
        _model_cache.clear()
        try:
            _model_cache[name] = WhisperModel(name, device="cpu", compute_type="int8",
                                              download_root=str(config.APP_DIR / "models"))
        except Exception as e:
            raise RuntimeError("Could not load the speech model. The first use downloads it "
                               f"(internet needed, about {'0.5' if name == 'small' else '1.5'} GB). "
                               f"Details: {e}") from e
    return _model_cache[name]


def _audio16k(path: str | Path) -> np.ndarray:
    cmd = [config.ffmpeg_exe(), "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path),
           "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"]
    p = subprocess.run(cmd, capture_output=True, **config._no_window())
    return np.frombuffer(p.stdout, dtype=np.float32)


def _join(words: list[str]) -> str:
    out = ""
    for w in words:
        if not w:
            continue
        if not out or w[0] in "'’.,;:!?" or out[-1] in "'’":
            out += w
        else:
            out += " " + w
    return out


BUILDUP_MAX_WORDS, BUILDUP_MAX_CHARS, BUILDUP_GAP = 6, 28, 0.45


def _buildup_cues(words: list[dict]) -> list[dict]:
    """Words pile up one by one (TAKING / TAKING A / TAKING A STEP), then the line clears."""
    phrases: list[list[dict]] = []
    cur: list[dict] = []
    for w in words:
        if not (w.get("text") or "").strip(".,;:!?…- "):
            continue
        if cur:
            joined = _join([x["text"] for x in cur] + [w["text"]])
            if (w["t0"] - cur[-1]["t1"] > BUILDUP_GAP or len(cur) >= BUILDUP_MAX_WORDS
                    or len(joined) > BUILDUP_MAX_CHARS or cur[-1]["text"][-1:] in ".?!…"):
                phrases.append(cur)
                cur = []
        cur.append(w)
    if cur:
        phrases.append(cur)
    cues: list[dict] = []
    for pi, ph in enumerate(phrases):
        nxt_phrase = phrases[pi + 1][0]["t0"] if pi + 1 < len(phrases) else ph[-1]["t1"] + 10
        for i, w in enumerate(ph):
            end = ph[i + 1]["t0"] if i + 1 < len(ph) else min(ph[-1]["t1"] + 0.4, nxt_phrase)
            end = max(end, w["t0"] + 0.1)
            cues.append({"start": round(w["t0"], 3), "end": round(end, 3),
                         "text": _join([x["text"] for x in ph[:i + 1]])})
    return cues


def build_cues(words: list[dict], style: str) -> list[dict]:
    """Group timed words into captions. tiktok = a few words at a time; classic = sentences;
    buildup = words accumulate until the phrase is complete."""
    if style == "buildup":
        return _buildup_cues(words)
    if style == "classic":
        max_chars, max_words, gap, max_dur, enders = 64, 14, 0.8, 5.0, ".?!…"
    else:
        max_chars, max_words, gap, max_dur, enders = 16, 3, 0.5, 2.5, ".?!…,;:"
    cues: list[dict] = []
    cur: list[dict] = []

    def flush():
        if cur:
            cues.append({"start": cur[0]["t0"], "end": cur[-1]["t1"], "text": _join([w["text"] for w in cur])})
            cur.clear()

    for w in words:
        if cur:
            text = _join([x["text"] for x in cur] + [w["text"]])
            if (w["t0"] - cur[-1]["t1"] > gap or len(text) > max_chars or len(cur) >= max_words
                    or w["t1"] - cur[0]["t0"] > max_dur or cur[-1]["text"][-1:] in enders):
                flush()
        cur.append(w)
    flush()
    for i, c in enumerate(cues):
        nxt = cues[i + 1]["start"] if i + 1 < len(cues) else c["end"] + 10
        c["end"] = max(c["end"], c["start"] + 0.3)
        c["end"] = min(c["end"] + 0.25, max(nxt, c["start"] + 0.1))
        c["start"], c["end"] = round(c["start"], 3), round(c["end"], 3)
    return cues


# ---- keyword captions (Instagram style) ----
COLORS = {"white": (255, 255, 255), "yellow": (255, 214, 10), "orange": (255, 92, 30), "red": (255, 45, 85),
          "pink": (255, 106, 213), "purple": (166, 107, 255), "blue": (61, 139, 255), "cyan": (34, 211, 238),
          "green": (60, 222, 130), "lime": (182, 245, 0)}
KW_COLORS = ["white", "yellow", "orange", "green"]
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def valid_color(v) -> bool:
    return isinstance(v, str) and (v in COLORS or bool(_HEX.match(v)))


def _rgb(v) -> tuple:
    if isinstance(v, str) and _HEX.match(v):
        return tuple(int(v[i:i + 2], 16) for i in (1, 3, 5))
    return COLORS.get(v or "white", COLORS["white"])
STOP = set("""
le la les l un une des du de d au aux et ou mais donc or ni car que qu qui quoi dont où ce cet cette ces c ça
je j tu il elle on nous vous ils elles me m te t se s lui leur leurs y en mon ma mes ton ta tes son sa ses notre
nos votre vos est es suis sont être était été avoir ai as a avons avez ont fait faire va vais vas vont pas ne n
plus très bien aussi alors comme avec pour par sur sous dans chez entre vers sans là ici oui non ben bon ok euh
hein genre tsé tout tous toute toutes faut peut veux veut vraiment juste encore déjà même
the a an and or but so of to in on at for with from by is are was were be been am it its this that these those
i you he she we they me my your his her our their them us do does did have has had not no yes just really very
like um uh okay ok can will would should could get got go going
""".split())
KW_TOOL = {
    "name": "submit_keywords",
    "description": "Pick the key words to show as captions.",
    "input_schema": {"type": "object", "required": ["keywords"], "properties": {"keywords": {
        "type": "array", "description": "In speaking order, not overlapping.",
        "items": {"type": "object", "required": ["from", "to", "color"], "properties": {
            "from": {"type": "integer", "description": "Index of the first word."},
            "to": {"type": "integer", "description": "Index of the last word (same as from for one word, at most 3 words)."},
            "color": {"type": "string", "enum": KW_COLORS}}}}}},
}


def _kw_clean(t: str) -> str:
    return t.lower().strip(".,;:!?…\"'’«»()").replace("’", "'").split("'")[-1]


def _kw_heuristic(words: list[dict]) -> list[dict]:
    cycle, picks, k = ["white", "white", "green", "white", "orange"], [], 0
    for i, w in enumerate(words):
        c = _kw_clean(w["text"])
        if any(ch.isdigit() for ch in c) or (len(c) >= 4 and c not in STOP):
            color = "yellow" if any(ch.isdigit() for ch in c) or len(c) >= 8 else cycle[k % len(cycle)]
            k += 1
            picks.append({"from": i, "to": i, "color": color})
    return picks


def _kw_claude(words: list[dict]) -> list[dict] | None:
    cfg = config.load_config()
    if not cfg.get("api_key"):
        return None
    from . import planner
    listing = " ".join(f"[{i}]{w['text']}" for i, w in enumerate(words))
    system = ("You pick keyword captions for an Instagram/TikTok video, like editors who show only the words that "
              "matter instead of full subtitles. From the transcript, pick about a third of the words: nouns, "
              "names, numbers, strong verbs and adjectives, punchlines. Short phrases of 2-3 words are fine when "
              "they belong together (e.g. a name, 'RS6 noire'). Skip filler and small words. Colors: mostly white; "
              "yellow for the most important words (names, numbers, the big claim), green for positive words, "
              "orange for strong or surprising words. Call submit_keywords.")
    try:
        res = planner.call_claude(cfg["api_key"], cfg.get("model") or config.MODELS[0],
                                  [{"type": "text", "text": "TRANSCRIPT (word index in brackets):\n" + listing}],
                                  tool=KW_TOOL, system=system)
        return res.get("keywords") or None
    except Exception:
        return None


def keyword_cues(words: list[dict]) -> list[dict]:
    picks = _kw_claude(words) or _kw_heuristic(words)
    cues, last = [], -1
    for p in picks:
        try:
            a, b = int(p["from"]), int(p["to"])
        except Exception:
            continue
        b = min(max(a, b), a + 2, len(words) - 1)
        if a <= last or not 0 <= a < len(words):
            continue
        last = b
        cues.append({"start": words[a]["t0"], "end": words[b]["t1"], "text": _join([w["text"] for w in words[a:b + 1]]),
                     "color": p.get("color") if p.get("color") in COLORS else "white"})
        col = cues[-1].pop("color")
        if col != "white":
            cues[-1]["marks"] = {str(i): col for i in range(b - a + 1)}
    for i, c in enumerate(cues):
        nxt = cues[i + 1]["start"] if i + 1 < len(cues) else c["end"] + 10
        c["text"] = c["text"].strip(".,;:…")
        c["end"] = min(max(c["end"] + 0.35, c["start"] + 0.5), max(nxt, c["start"] + 0.25))
        c["start"], c["end"] = round(c["start"], 3), round(c["end"], 3)
    return [c for c in cues if c["text"]]


def merge_elisions(words: list[dict]) -> list[dict]:
    """The speech model often returns "d" + "'endurance" (or "-tu") as separate words; glue them
    back so a caption never breaks in the middle of one."""
    out: list[dict] = []
    for w in words:
        t = w["text"]
        if out and (len(t) > 1 and t[0] in "'’-" or out[-1]["text"].endswith(("'", "’"))):
            out[-1] = {**out[-1], "t1": w["t1"], "text": out[-1]["text"] + t}
        else:
            out.append(w)
    return out


def transcribe(video: str, language: str, style: str, quality: str, progress) -> dict:
    if not Path(video).is_file():
        raise ValueError("That video file was not found.")
    progress("Reading the sound", 0.02)
    audio = _audio16k(video)
    if len(audio) < 16000 * 0.5:
        raise ValueError("This video has no sound to transcribe.")
    total = len(audio) / 16000.0
    progress("Loading the speech model (first use downloads it)", 0.05)
    model = _load_model(quality)
    lang = language if language in LANGS else None
    progress("Listening", 0.1)
    segments, info = model.transcribe(audio, language=lang, word_timestamps=True, vad_filter=True)
    words: list[dict] = []
    for seg in segments:
        got = False
        for w in (seg.words or []):
            t = (w.word or "").strip()
            if t:
                words.append({"t0": float(w.start), "t1": float(w.end), "text": t})
                got = True
        if not got and (seg.text or "").strip():
            words.append({"t0": float(seg.start), "t1": float(seg.end), "text": seg.text.strip()})
        progress(f"Listening ({min(total, seg.end):.0f}s of {total:.0f}s)", 0.1 + 0.88 * min(1.0, seg.end / total))
    if not words:
        raise ValueError("No speech was found in this video.")
    words = merge_elisions(words)
    if style == "keywords":
        progress("Picking the key words", 0.99)
    cues = keyword_cues(words) if style == "keywords" else build_cues(words, style)
    return {"video": str(video), "cues": cues, "words": words,
            "language": getattr(info, "language", lang or ""), "duration": round(total, 2)}


def _ass_time(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_srt(cues: list[dict], out: Path) -> None:
    lines = []
    for i, c in enumerate(cues):
        lines += [str(i + 1), f"{_srt_time(c['start'])} --> {_srt_time(c['end'])}", c["text"], ""]
    out.write_text("\n".join(lines), encoding="utf-8")


def write_ass(cues: list[dict], out: Path, w: int, h: int, style: str) -> None:
    portrait = h > w
    if style == "classic":
        font, bold = "Arial", -1
        size = round(0.045 * w) if portrait else round(0.05 * h)
        margin_v = round((0.12 if portrait else 0.06) * h)
    else:
        font, bold = "Anton", 0
        size = round(0.085 * w) if portrait else round(0.075 * h)
        margin_v = round((0.22 if portrait else 0.10) * h)
    outline, shadow, margin_h = max(2, round(size * 0.07)), max(1, round(size * 0.03)), round(0.06 * w)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H78000000,{bold},0,0,0,100,100,0,0,1,{outline},{shadow},2,{margin_h},{margin_h},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rows = []
    for c in cues:
        text = c["text"].replace("{", "(").replace("}", ")").replace("\r", "").replace("\n", "\\N")
        if style != "classic":
            text = text.upper()
        rows.append(f"Dialogue: 0,{_ass_time(c['start'])},{_ass_time(c['end'])},Default,,0,0,0,,{text}")
    out.write_text(head + "\n".join(rows) + "\n", encoding="utf-8-sig")


def _sub_font(style: str, size: int):
    from PIL import ImageFont
    names = ([str(config.FONT_PATH)] if style != "classic" else []) + \
        ["arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _wrap(draw, text: str, font, max_w: int) -> list[str]:
    lines: list[str] = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split():
            t = (cur + " " + word).strip()
            if cur and draw.textlength(t, font=font) > max_w:
                lines.append(cur)
                cur = word
            else:
                cur = t
        if cur:
            lines.append(cur)
    return lines or [""]


MARK_SCALE = 1.3   # marked words are this much bigger
POP = [0.45, 0.75, 1.02, 1.12, 1.06, 1.0]   # scale per frame (30 fps) as a keyword pops in


def _rich_img(text: str, marks: dict, size: int, style: str, max_w: int, upper: bool, mark_scale: float = MARK_SCALE,
              sizes: dict | None = None, line_scale: float = 1.0):
    """Caption as a tight transparent image: white words, marked words colored, each word at its own size
    (line_scale for the whole line, sizes[i] per word; marked words default to mark_scale), wrapped and centered."""
    from PIL import Image, ImageDraw
    words = text.split()
    if upper:
        words = [w.upper() for w in words]
    sizes = sizes or {}
    size = max(8, round(size * line_scale))
    cache: dict[int, object] = {}

    def font(px: int):
        if px not in cache:
            cache[px] = _sub_font(style, px)
        return cache[px]

    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    toks, scales = [], []
    for i, wd in enumerate(words):
        col = marks.get(str(i))
        sc = float(sizes.get(str(i)) or (mark_scale if col else 1.0))
        f = font(max(8, round(size * sc)))
        toks.append((wd, col, f, probe.textlength(wd, font=f)))
        scales.append(sc)
    space = probe.textlength(" ", font=font(size))
    lines, cur, cw = [], [], 0.0
    for t in toks:
        add = t[3] + (space if cur else 0)
        if cur and cw + add > max_w:
            lines.append(cur)
            cur, cw = [], 0.0
            add = t[3]
        cur.append(t)
        cw += add
    if cur:
        lines.append(cur)
    outline, shadow = max(2, round(size * 0.08)), max(1, round(size * 0.035))

    def metrics(f):
        a_, d_ = f.getmetrics() if hasattr(f, "getmetrics") else (size, size // 4)
        return a_, d_

    info = []
    for ln in lines:
        asc = max(metrics(t[2])[0] for t in ln)
        desc = max(metrics(t[2])[1] for t in ln)
        width = sum(t[3] for t in ln) + space * (len(ln) - 1)
        info.append((asc, desc, width))
    pad = outline * 2 + shadow + 4
    W = int(max(i[2] for i in info)) + 2 * pad
    H = int(sum(i[0] + i[1] for i in info) * 1.02) + 2 * pad
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    y = pad
    for ln, (asc, desc, width) in zip(lines, info):
        x = (W - width) / 2
        base = y + asc
        for wd, col, f, tw in ln:
            ol = max(2, round(outline * (getattr(f, "size", size) / size)))
            d.text((x + shadow, base + shadow), wd, font=f, anchor="ls", fill=(0, 0, 0, 130), stroke_width=ol, stroke_fill=(0, 0, 0, 130))
            d.text((x, base), wd, font=f, anchor="ls", fill=_rgb(col) + (255,), stroke_width=ol, stroke_fill=(0, 0, 0, 255))
            x += tw + space
        y += round((asc + desc) * 1.02)
    return img


def _cue_png(text: str, out: Path, w: int, h: int, style: str, marks: dict | None = None,
             sizes: dict | None = None, line_scale: float = 1.0) -> None:
    from PIL import Image
    portrait = h > w
    if style == "classic":
        size = round(0.045 * w) if portrait else round(0.05 * h)
        margin_v = round((0.12 if portrait else 0.06) * h)
    elif style == "buildup":
        size = round(0.05 * w) if portrait else round(0.045 * h)
        margin_v = round((0.30 if portrait else 0.14) * h)
    else:
        size = round(0.085 * w) if portrait else round(0.075 * h)
        margin_v = round((0.22 if portrait else 0.10) * h)
    rich = _rich_img(text, marks or {}, size, style, int(w * 0.88), style != "classic", sizes=sizes, line_scale=line_scale)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    img.alpha_composite(rich, (max(0, (w - rich.width) // 2), max(0, h - margin_v - rich.height)))
    img.save(out, compress_level=1)


def _kw_text_img(text: str, marks: dict, w: int, h: int, sizes: dict | None = None, line_scale: float = 1.0):
    size = round(0.12 * w) if h > w else round(0.10 * h)
    img = _rich_img(text, marks, size, "keywords", int(w * 0.88), True, 1.2, sizes, line_scale)
    while img.width > w * 0.95 and size > 30:
        size = int(size * 0.9)
        img = _rich_img(text, marks, size, "keywords", int(w * 0.88), True, 1.2, sizes, line_scale)
    return img


def _kw_canvas(word, scale: float, rise: int, w: int, h: int):
    from PIL import Image
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    im = word if abs(scale - 1) < 1e-3 else word.resize((max(1, round(word.width * scale)), max(1, round(word.height * scale))), Image.LANCZOS)
    cy = round(h * (0.64 if h > w else 0.70)) + rise
    canvas.alpha_composite(im, (round((w - im.width) / 2), round(cy - im.height / 2)))
    return canvas


def _kw_frame(word, scale: float, rise: int, out: Path, w: int, h: int) -> None:
    _kw_canvas(word, scale, rise, w, h).save(out, compress_level=1)


def preview_png(cue: dict, w: int, h: int, style: str, max_side: int = 1280) -> bytes:
    """One caption exactly as the burn draws it (full frame, transparent), scaled down for the live preview."""
    import io
    from PIL import Image
    c = (_clean([cue]) or [{"text": "", "start": 0, "end": 1}])[0]
    if style == "keywords":
        img = _kw_canvas(_kw_text_img(c["text"], c.get("marks") or {}, w, h, c.get("wsize"), float(c.get("size") or 1.0)), 1.0, 0, w, h)
    else:
        import threading
        tmp = config.WORK_DIR / f"subs_preview_{threading.get_ident()}.png"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        _cue_png(c["text"], tmp, w, h, style, c.get("marks"), c.get("wsize"), float(c.get("size") or 1.0))
        img = Image.open(tmp)
    k = min(1.0, max_side / max(w, h))
    if k < 1:
        img = img.resize((round(w * k), round(h * k)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=1)
    return buf.getvalue()


def _draw_cues(cues: list[dict], work: Path, w: int, h: int, style: str, total: float) -> Path:
    """One transparent PNG per line plus a blank one, chained with exact timings in an ffconcat list."""
    from PIL import Image
    blank = work / "blank.png"
    Image.new("RGBA", (w, h), (0, 0, 0, 0)).save(blank)
    q = lambda p: "file '" + p.resolve().as_posix().replace("'", "'\\''") + "'"  # noqa: E731
    rows, t = ["ffconcat version 1.0"], 0.0
    for k, c in enumerate(cues):
        start, end = max(t, c["start"]), max(c["end"], c["start"])
        if end - start < 0.04:
            continue
        if start - t >= 0.01:
            rows += [q(blank), f"duration {start - t:.3f}"]
        if style == "keywords":
            word = _kw_text_img(c["text"], c.get("marks") or {}, w, h, c.get("wsize"), float(c.get("size") or 1.0))
            n_anim = min(len(POP), max(0, int((end - start) * 30) - 2))
            for f in range(n_anim):
                png = work / f"cue_{k:04d}_{f}.png"
                _kw_frame(word, POP[f], round(0.02 * h * (1 - f / max(1, n_anim - 1))), png, w, h)
                rows += [q(png), "duration 0.0333"]
            png = work / f"cue_{k:04d}.png"
            _kw_frame(word, 1.0, 0, png, w, h)
            rows += [q(png), f"duration {max(0.04, end - start - n_anim / 30):.3f}"]
        else:
            png = work / f"cue_{k:04d}.png"
            _cue_png(c["text"], png, w, h, style, c.get("marks"), c.get("wsize"), float(c.get("size") or 1.0))
            rows += [q(png), f"duration {end - start:.3f}"]
        t = end
    rows += [q(blank), f"duration {max(0.1, total - t + 1):.3f}", q(blank)]
    lst = work / "subs.ffconcat"
    lst.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return lst


def _clean(cues: list[dict]) -> list[dict]:
    out = []
    for c in cues:
        try:
            s, e, t = float(c["start"]), float(c["end"]), str(c.get("text") or "").strip()
        except Exception:
            continue
        if t and e > s:
            out.append({"start": s, "end": e, "text": t[:300]})
            n = len(t.split())
            marks = {str(int(k)): v for k, v in (c.get("marks") or {}).items()
                     if str(k).isdigit() and int(k) < n and valid_color(v)}
            if not marks and c.get("color") in COLORS and c["color"] != "white":  # older keyword cues
                marks = {str(i): c["color"] for i in range(n)}
            if marks:
                out[-1]["marks"] = marks
            ws = {}
            for k, v in (c.get("wsize") or {}).items():
                try:
                    if str(k).isdigit() and int(k) < n:
                        ws[str(int(k))] = round(max(0.4, min(3.0, float(v))), 2)
                except (TypeError, ValueError):
                    pass
            if ws:
                out[-1]["wsize"] = ws
            try:
                ls = round(max(0.4, min(3.0, float(c.get("size") or 1.0))), 2)
            except (TypeError, ValueError):
                ls = 1.0
            if ls != 1.0:
                out[-1]["size"] = ls
    return sorted(out, key=lambda c: c["start"])


def close_gaps(cues: list[dict], limit: float = 0.3) -> list[dict]:
    """Hold a line until the next one when the pause is tiny: a few empty frames look like a flicker."""
    for a, b in zip(cues, cues[1:]):
        if 0 < b["start"] - a["end"] < limit:
            a["end"] = b["start"]
    return cues


def _free_name(p: Path) -> Path:
    k, q = 2, p
    while q.exists():
        q = p.with_name(f"{p.stem}_{k}{p.suffix}")
        k += 1
    return q


def burn(video: str, cues: list[dict], style: str, progress,
         out_dir: Path | None = None, out_name: str | None = None) -> dict:
    src = Path(video)
    if not src.is_file():
        raise ValueError("That video file was not found.")
    cues = close_gaps(_clean(cues))
    if not cues:
        raise ValueError("There are no subtitle lines to add.")
    info = config.probe(src)
    w, h = info["width"], info["height"]
    if abs(info.get("rotation", 0)) in (90, 270):
        w, h = h, w
    progress("Checking for black bars", 0.05)
    crop = config.detect_bars(src, float(info.get("duration") or 0))
    if crop:
        w, h = crop[0], crop[1]
    if not w or not h:
        raise ValueError("Could not read that video.")
    if out_dir is not None:
        out_dir = Path(out_dir)
        stem = out_name or f"{src.stem}_subtitled"
        srt, out = out_dir / f"{stem}.srt", out_dir / f"{stem}.mp4"
        write_srt(cues, srt)
    else:
        out_dir = src.parent
        try:
            srt = _free_name(out_dir / f"{src.stem}.srt")
            write_srt(cues, srt)
        except OSError:
            out_dir = config.WORK_DIR / "subtitled"
            out_dir.mkdir(parents=True, exist_ok=True)
            srt = _free_name(out_dir / f"{src.stem}.srt")
            write_srt(cues, srt)
        out = _free_name(out_dir / f"{src.stem}_subtitled.mp4")
    # Subtitles are drawn as transparent images and overlaid, so it works with any ffmpeg
    # (the Windows build has no libass, so its "subtitles" filter is missing).
    progress("Drawing the subtitles", 0.1)
    work = config.WORK_DIR / "subs_tmp"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    lst = _draw_cues(cues, work, w, h, style, float(info.get("duration") or cues[-1]["end"] + 1))
    from .render import _hdr_chain

    pre = ",".join(_hdr_chain()) + "," if info.get("hdr") and _hdr_chain() else ""
    cropf = f"crop={crop[0]}:{crop[1]}:{crop[2]}:{crop[3]}," if crop else ""
    graph = (f"[0:v]{pre}{cropf}setpts=PTS-STARTPTS[b];[1:v]format=rgba[s];"
             "[b][s]overlay=0:0:eof_action=repeat:format=auto,format=yuv420p[out]")
    progress("Adding subtitles to the video", 0.3)
    args = ["-i", str(src.resolve()), "-f", "concat", "-safe", "0", "-i", str(lst),
            "-filter_complex", graph, "-map", "[out]", *config.video_enc(w, h)]
    args += (["-map", "0:a?", "-c:a", "aac", "-b:a", "192k"] if info["has_audio"] else ["-an"])
    dur = float(info.get("duration") or 0)
    args += (["-t", f"{dur:.3f}"] if dur else []) + ["-movflags", "+faststart", str(out.resolve())]
    if dur:
        config.run_ffmpeg_progress(args, dur, lambda f: progress("Adding subtitles to the video", 0.3 + 0.69 * f),
                                   what="Adding subtitles")
    else:
        config.run_ffmpeg_checked(args, what="Adding subtitles", timeout=7200)
    progress("Done", 1.0)
    return {"video": str(out), "srt": str(srt), "out_dir": str(out_dir), "note": "", "size": [w, h],
            "crop": list(crop) if crop else None}
