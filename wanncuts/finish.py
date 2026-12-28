"""Finish a video that is already edited: find its cuts, then add a look, flashes,
shakes, zooms, text, music and a new format on top, following a prompt."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

from . import config, planner
from .render import LOOKS, _even, _geometry, _hdr_chain, _needs_blur, text_png
from .subtitles import _free_name

MAX_SHEET_SHOTS = 40
EFFECTS = ["none", "rgb_split", "shake", "glitch"]
TRANSITIONS = ["cut", "flash", "dip_black", "whip_left", "whip_right", "zoom_blur", "blur", "light_leak"]
MOTIONS = ["none", "punch_in", "zoom_in", "zoom_out"]

TOOL = {
    "name": "submit_finish_plan",
    "description": "Submit the finishing touches for the existing video.",
    "input_schema": {
        "type": "object",
        "properties": {
            "look": {"type": "string", "enum": planner.LOOKS, "description": "Color grade applied to the whole video. Use \"gym\" only for gym/fitness footage."},
            "vignette": {"type": "boolean"},
            "grain": {"type": "boolean"},
            "original_sound": {"type": "string", "enum": ["keep", "mute"]},
            "intensity": {"type": "string", "enum": planner.STRENGTHS,
                          "description": "Default strength of transitions and effects."},
            "shots": {
                "type": "array",
                "description": "Only the shots that get something. Shots not listed stay as they are.",
                "items": {
                    "type": "object",
                    "properties": {
                        "shot": {"type": "integer", "description": "Shot number from the list."},
                        "flash": {"type": "boolean", "description": "White flash on the cut into this shot (same as transition flash)."},
                        "transition": {"type": "string", "enum": TRANSITIONS,
                                       "description": "Transition on the cut INTO this shot (not for shot 1)."},
                        "effect": {"type": "string", "enum": EFFECTS},
                        "strength": {"type": "string", "enum": planner.STRENGTHS},
                        "color": planner.COLOR_SCHEMA,
                        "motion": {"type": "string", "enum": MOTIONS},
                        "text": {"type": "string", "description": "Short on-screen text (max ~4 words)."},
                        "text_position": {"type": "string", "enum": ["top", "center", "bottom"]},
                    },
                    "required": ["shot"],
                },
            },
            "notes": {"type": "string", "description": "2-3 sentences: what you added and why."},
            "caption": {"type": "string", "description": "A ready-to-post Instagram/TikTok caption for this video (1-3 short lines, in the language of the user's prompt, at most 2 emojis, end with a call to action if it fits)."},
            "hashtags": {"type": "array", "items": {"type": "string"}, "description": "8-15 relevant hashtags without the # sign, mixing broad and niche/local ones."},
            "cover": {"type": "object", "description": "Cover image (thumbnail) for the post.",
                      "properties": {"at": {"type": "number", "description": "Second in the final video with the most striking frame."},
                                     "title": {"type": "string", "description": "2-5 word title drawn big on the cover, in the language of the prompt."}}},
        },
        "required": ["look", "shots", "notes"],
    },
}

SYSTEM = """You are a short-form video finisher. The user gives you a video that is already cut, as a numbered shot list with one still per shot, and asks for finishing touches. Call submit_finish_plan.

What you can add: one color look for the whole video, a color correction on any single shot (exposure, contrast, saturation, warmth: use it to match shots to each other, or when the user asks to change one clip's color), vignette, film grain, a transition on the cut into a shot (flash, dip_black, whip_left/whip_right = fast camera whip with motion blur, zoom_blur = punchy zoom-through, blur = soft blur in and out, light_leak = warm glow), an effect on a shot (rgb_split accent, soft shake for impact, glitch bursts), a punch-in or slow zoom on a shot, short bold text over a shot, and whether the original sound stays. Strength of transitions and effects: "intensity" for the whole video and "strength" per shot (subtle, medium, strong); calm videos use subtle, hype videos medium, strong only when asked. Keep most cuts plain and effects for a few key moments. You cannot re-order, trim or remove shots.

Rules: do what the prompt asks and little else. Accents work when rare: flashes on a few strong cuts (reveals, beat changes), not every cut, unless the user asks for all. Do not add text unless asked, and write it in the language of the prompt. Keep the original sound unless told to mute it. Stills marked with a shot number that is missing from the sheets were not shown; treat those shots conservatively."""


def detect_shots(video: Path, duration: float) -> list[tuple[float, float]]:
    """Frame-accurate cut detection with ffmpeg's scene score."""
    p = config.run_ffmpeg(["-i", str(video), "-an", "-sn", "-dn",
                           "-vf", "scale=320:-2,select='gt(scene,0.30)',showinfo", "-f", "null", "-"], timeout=3600)
    cuts = [float(m) for m in re.findall(r"pts_time:([\d.]+)", p.stderr)]
    times = [0.0]
    for t in sorted(cuts):
        if t - times[-1] >= 0.2 and duration - t >= 0.2:
            times.append(t)
    return [(a, b) for a, b in zip(times, times[1:] + [duration])]


def analyze(video: str, progress) -> dict:
    src = Path(video)
    if not src.is_file():
        raise ValueError("That video file was not found.")
    info = config.probe(src)
    if not info["has_video"] or info["duration"] <= 0:
        raise ValueError("Could not read that video.")
    w, h = info["width"], info["height"]
    if abs(info.get("rotation", 0)) in (90, 270):
        w, h = h, w
    progress("Checking for black bars", 0.03)
    crop = config.detect_bars(src, info["duration"])
    if crop:
        w, h = crop[0], crop[1]
    cropf = f"crop={crop[0]}:{crop[1]}:{crop[2]}:{crop[3]}," if crop else ""
    progress("Finding the cuts", 0.05)
    shots = detect_shots(src, info["duration"])
    key = hashlib.sha1(f"{src.resolve()}|{src.stat().st_size}|{int(src.stat().st_mtime)}".encode()).hexdigest()[:12]
    work = config.WORK_DIR / "finish" / key
    (work / "thumbs").mkdir(parents=True, exist_ok=True)
    step = max(1, -(-len(shots) // MAX_SHEET_SHOTS))
    items = []
    for k in range(0, len(shots), step):
        a, b = shots[k]
        name = f"s_{k + 1:03d}.jpg"
        f = work / "thumbs" / name
        if not f.exists():
            config.run_ffmpeg(["-ss", f"{(a + b) / 2:.3f}", "-i", str(src), "-frames:v", "1",
                               "-vf", cropf + "scale=360:360:force_original_aspect_ratio=decrease", "-q:v", "4", str(f)], timeout=120)
        if f.exists():
            items.append({"id": f"S{k + 1:02d}", "kind": "photo", "thumb": name})
        progress(f"Looking at shot {k + 1} of {len(shots)}", 0.1 + 0.1 * k / max(1, len(shots)))
    return {"video": str(src), "w": w, "h": h, "fps": info["fps"] or 30.0, "duration": info["duration"],
            "has_audio": info["has_audio"], "hdr": info["hdr"], "shots": shots, "work": str(work), "items": items,
            "crop": list(crop) if crop else None}


def fallback_plan(an: dict, prompt: str) -> dict:
    p = prompt.lower()
    look = "natural"
    for name, pat in [("bw", r"black and white|noir et blanc|\bb&w\b|monochrome"), ("moody", r"moody|sombre|dark"),
                      ("cinematic", r"cin[ée]ma"), ("warm", r"warm|chaud"), ("cool", r"\bcool\b|froid|cold"),
                      ("punchy", r"punch|dynami|hype|vibrant|pop|energ|énerg")]:
        if re.search(pat, p):
            look = name
            break
    n = len(an["shots"])
    shots: dict[int, dict] = {}
    if re.search(r"flash", p):
        for k in range(2, n + 1):
            shots.setdefault(k, {"shot": k})["flash"] = True
    if re.search(r"zoom|punch", p):
        for k in range(1, n + 1, 3):
            shots.setdefault(k, {"shot": k})["motion"] = "punch_in"
    return {"look": look, "vignette": bool(re.search(r"vignet", p)), "grain": bool(re.search(r"grain|film", p)),
            "original_sound": "mute" if re.search(r"mute|no sound|sans son|muet", p) else "keep",
            "shots": list(shots.values()), "planner": "built-in (no API key)",
            "notes": "Built with the offline planner (no API key set): it matched keywords in your prompt "
                     "(look, flash, zoom, grain, vignette) and cannot see the video. "
                     "Add a Claude API key in Settings for touches that really follow your prompt."}


def make_plan(an: dict, prompt: str, settings: dict, music_bpm: float | None,
              previous: dict | None = None, feedback: str = "", history: list[str] | None = None) -> dict:
    cfg = config.load_config()
    if not cfg.get("api_key"):
        return fallback_plan(an, prompt)
    content: list[dict] = []
    for n, sheet in enumerate(planner.build_contact_sheets(an["items"], Path(an["work"]) / "thumbs")):
        content.append({"type": "text", "text": f"Stills, sheet {n + 1} (label = shot number):"})
        content.append(planner._img_block(sheet))
    rows = [f"S{k + 1:02d} | starts {a:.2f}s | {b - a:.2f}s long" for k, (a, b) in enumerate(an["shots"])]
    text = (f"USER PROMPT:\n{prompt.strip()}\n\nVIDEO: {an['duration']:.1f} s, {an['w']}x{an['h']}, "
            f"{'has' if an['has_audio'] else 'no'} sound. Output format: {settings['aspect']}."
            + (f" Music will be added ({music_bpm} BPM)." if music_bpm else "")
            + f"\n\nSHOTS ({len(rows)}):\n" + "\n".join(rows))
    if previous:
        slim = {k: previous.get(k) for k in ("look", "vignette", "grain", "original_sound", "shots", "notes")}
        text += ("\n\nCURRENT PLAN (already rendered and reviewed):\n" + json.dumps(slim, ensure_ascii=False)
                 + planner.history_text(history)
                 + f"\n\nNEW FEEDBACK - revise the plan accordingly and keep everything that was not criticised:\n{feedback.strip()}")
    content.append({"type": "text", "text": text})
    model = cfg.get("model") or config.MODELS[0]
    plan = planner.call_claude(cfg["api_key"], model, content, tool=TOOL, system=SYSTEM)
    plan["planner"] = model
    return plan


def normalize(raw: dict, an: dict) -> dict:
    n = len(an["shots"])
    shots = {}
    for s in raw.get("shots") or []:
        try:
            k = int(s.get("shot"))
        except Exception:
            continue
        if not 1 <= k <= n:
            continue
        a, b = an["shots"][k - 1]
        tr = s.get("transition") if s.get("transition") in TRANSITIONS and k > 1 else "cut"
        if tr == "flash":
            s["flash"] = True
        e = {"shot": k, "start": a, "end": b, "flash": bool(s.get("flash")) or tr == "flash",
             "transition": tr if tr not in ("cut", "flash") else "cut",
             "strength": s.get("strength") if s.get("strength") in planner.STRENGTHS else None,
             "effect": s.get("effect") if s.get("effect") in EFFECTS else "none",
             "motion": s.get("motion") if s.get("motion") in MOTIONS else "none",
             "color": planner.norm_color(s.get("color")),
             "text": str(s.get("text") or "").strip()[:60],
             "text_position": s.get("text_position") if s.get("text_position") in ("top", "center", "bottom") else "bottom"}
        if k in shots:   # same shot listed twice: keep what each entry set
            old = shots[k]
            for f, d in (("flash", False), ("transition", "cut"), ("strength", None), ("effect", "none"),
                         ("motion", "none"), ("color", planner.norm_color(None)), ("text", "")):
                if e[f] == d or not e[f]:
                    e[f] = old[f]
            if not str(s.get("text") or "").strip():
                e["text_position"] = old["text_position"]
        if (e["flash"] or e["transition"] != "cut" or e["effect"] != "none" or e["motion"] != "none"
                or e["text"] or e["color"]):
            shots[k] = e
    return {"look": raw.get("look") if raw.get("look") in planner.LOOKS else "natural",
            "vignette": bool(raw.get("vignette")), "grain": bool(raw.get("grain")),
            "original_sound": "mute" if raw.get("original_sound") == "mute" else "keep",
            "intensity": raw.get("intensity") if raw.get("intensity") in planner.STRENGTHS else "medium",
            "shots": [shots[k] for k in sorted(shots)], "notes": str(raw.get("notes") or ""),
            "planner": raw.get("planner", ""),
            "caption": str(raw.get("caption") or "").strip()[:2200],
            "hashtags": [h.strip().lstrip("#").replace(" ", "")[:40] for h in (raw.get("hashtags") or [])
                         if isinstance(h, str) and h.strip()][:20],
            "cover": raw.get("cover") if isinstance(raw.get("cover"), dict) else {}}


def _gate(a: float, b: float, var: str) -> str:
    return f"gte({var},{a:.3f})*lt({var},{b:.3f})"


def _subject_track(an: dict, crop) -> tuple[str, str]:
    """Per-shot subject position as ffmpeg expressions of t (crop x/y centre, 0..1)."""
    from . import focus
    W, H = an["w"], an["h"]
    cache = Path(an["work"])
    xs, ys = [], []
    for s in an["shots"]:
        a, b = (float(s["start"]), float(s["end"])) if isinstance(s, dict) else (float(s[0]), float(s[1]))
        cx, cy = focus.shot_center({"path": an["video"], "kind": "video", "src_in": a,
                                    "duration": max(0.3, b - a), "speed": 1.0}, cache)
        if crop:   # source coordinates -> coordinates inside the cropped picture
            cx = min(1.0, max(0.0, (cx * W - crop[2]) / crop[0]))
            cy = min(1.0, max(0.0, (cy * H - crop[3]) / crop[1]))
        xs.append((a, b, cx))
        ys.append((a, b, cy))

    def expr(vals):
        e = "0.5"
        for a, b, v in reversed(vals):
            e = f"if(between(t,{a:.3f},{b:.3f}),{v:.3f},{e})"
        return e
    return expr(xs), expr(ys)


def render(an: dict, plan: dict, settings: dict, music: str | None, progress,
           out_dir: Path | None = None, out_name: str | None = None) -> dict:
    src = Path(an["video"])
    aspect = settings.get("aspect", "keep")
    if aspect in config.ASPECTS:
        w, h = config.ASPECTS[aspect]
        if settings.get("uhd"):
            w, h = w * 2, h * 2
    else:
        w, h = config.fit_long_side(_even(an["w"]), _even(an["h"]), 3840 if settings.get("uhd") else 1920)
    fps = an["fps"]
    fps = int(round(fps)) if abs(fps - round(fps)) < 0.11 else fps
    fps = min(60, fps)
    dur = an["duration"]
    shots = plan["shots"]
    moves = [s for s in shots if s["motion"] != "none" or s["effect"] == "shake"]
    ss = 1.5 if moves and w * h <= 1920 * 1080 * 1.3 else 1.0
    gw, gh = (_even(w * ss), _even(h * ss)) if moves else (w, h)

    inputs = ["-i", str(src.resolve())]
    crop = an.get("crop")
    head = "[0:v]" + ",".join((_hdr_chain() if an["hdr"] else []) + ([f"crop={crop[0]}:{crop[1]}:{crop[2]}:{crop[3]}"] if crop else [])
                              + [f"fps={fps}", "setpts=PTS-STARTPTS"]) + "[g0]"
    blur = settings.get("framing") == "blur" and _needs_blur(an["w"], an["h"], w, h)
    center = (0.5, 0.5)
    sw, sh = (crop[0], crop[1]) if crop else (an["w"], an["h"])
    if not blur and abs((sw / sh) - (w / h)) / (w / h) > 0.15:   # reframing: follow the subject shot by shot
        progress("Finding the subject in each shot", 0.3)
        center = _subject_track(an, crop)
    graph = [head, _geometry(gw, gh, "blur" if blur else "crop", center)]

    chain: list[str] = []
    K = lambda s: planner.STRENGTH_K.get(s.get("strength") or plan.get("intensity") or "medium", 1.0)  # noqa: E731
    td = 0.2
    trs = [s for s in shots if s.get("transition", "cut") != "cut" and s["start"] > td]
    if moves or any(s["transition"] in ("whip_left", "whip_right", "zoom_blur") for s in trs):
        z, xs, ys = ["1"], [], []
        for s in moves:
            a, b = s["start"], s["end"]
            g = _gate(a, b, "in_time")
            if s["effect"] == "shake":   # soft, low-frequency shake; amplitude follows the strength
                amp = 0.012 * K(s) + 0.004
                z.append(f"{2 * amp:.4f}*{g}")
                xs.append(f"(0.7*sin(on*0.83)+0.3*sin(on*2.1))*{g}")
                ys.append(f"(0.7*cos(on*0.97)+0.3*sin(on*1.7))*{g}")
            if s["motion"] == "punch_in":
                z.append(f"0.14*min(1,(in_time-{a:.3f})/0.12)*{g}")
            elif s["motion"] == "zoom_in":
                z.append(f"0.10*(in_time-{a:.3f})/{max(0.1, b - a):.3f}*{g}")
            elif s["motion"] == "zoom_out":
                z.append(f"0.10*(1-(in_time-{a:.3f})/{max(0.1, b - a):.3f})*{g}")
        for s in trs:   # animate both sides of the cut into this shot
            c, k = s["start"], K(s)
            p_out = f"pow(max(0,min(1,(in_time-{c - td:.3f})/{td})),2)*{_gate(c - td, c, 'in_time')}"
            p_in = f"pow(max(0,min(1,1-(in_time-{c:.3f})/{td})),2)*{_gate(c, c + td, 'in_time')}"
            if s["transition"] == "zoom_blur":
                z.append(f"{0.55 * k:.3f}*({p_out}+{p_in})")
            elif s["transition"] in ("whip_left", "whip_right"):
                dr = 1 if s["transition"] == "whip_left" else -1
                z.append(f"{0.35 * k:.3f}*({_gate(c - td, c + td, 'in_time')})")
                xs.append(f"({dr}*{p_out}-({dr})*{p_in})")
        xo = "+".join(xs) if xs else "0"
        yo = "+".join(ys) if ys else "0"
        chain.append(f"zoompan=z='{'+'.join(z)}':x='max(0,min(iw-iw/zoom,(iw-iw/zoom)*(0.5+0.5*({xo}))))'"
                     f":y='max(0,min(ih-ih/zoom,(ih-ih/zoom)*(0.5+0.5*({yo}))))':d=1:s={w}x{h}:fps={fps}")
    for s in trs:
        c, k = s["start"], K(s)
        win = f"between(t,{c - td:.3f},{c + td:.3f})"
        if s["transition"] in ("whip_left", "whip_right"):
            chain.append(f"avgblur=sizeX={max(3, int(36 * k * w / 1080))}:sizeY=1:enable='{win}'")
        elif s["transition"] == "zoom_blur":
            chain.append(f"gblur=sigma={6 * k * w / 1080:.2f}:enable='{win}'")
        elif s["transition"] == "blur":
            chain.append(f"gblur=sigma={7 * k * w / 1080:.2f}:enable='{win}'")
            chain.append(f"gblur=sigma={10 * k * w / 1080:.2f}:enable='between(t,{c - td / 2:.3f},{c + td / 2:.3f})'")
    chain += LOOKS.get(plan["look"], LOOKS["natural"])
    for s in shots:
        chain += planner.color_filters(s.get("color"), (s["start"], s["end"]))
    flashes = [s["start"] for s in shots if s["flash"]][:60]
    bright = [f"0.65*max(0,1-(t-{t:.3f})/0.22)*{_gate(t, t + 0.22, 't')}" for t in flashes]
    for s in trs:
        c, k = s["start"], K(s)
        bump = f"max(0,1-abs(t-{c:.3f})/{td * 1.5:.3f})"
        if s["transition"] == "dip_black":
            bright.append(f"-0.9*{bump}")
        elif s["transition"] == "light_leak":
            bright.append(f"{0.16 * k:.3f}*{bump}")
            chain.append(f"colorbalance=rs={0.2 * k:.2f}:rm={0.25 * k:.2f}:rh={0.15 * k:.2f}:bs=-{0.12 * k:.2f}:"
                         f"bm=-{0.15 * k:.2f}:enable='between(t,{c - td * 1.5:.3f},{c + td * 1.5:.3f})'")
    if bright:
        chain.append(f"eq=brightness='{'+'.join(bright)}':eval=frame")
    for s in shots:
        k = K(s)
        if s["effect"] == "rgb_split":
            px = max(3, int(12 * k))
            chain.append(f"rgbashift=rh=-{px}:bh={px}:enable='between(t,{s['start']:.3f},{min(s['end'], s['start'] + 0.35):.3f})'")
        elif s["effect"] == "glitch":
            px = max(4, int(16 * k))
            g = f"lt(mod(n,9),2)*between(t,{s['start']:.3f},{min(s['end'], s['start'] + 0.75):.3f})"
            chain.append(f"rgbashift=rh=-{px}:gv={px // 2}:bh={px}:enable='{g}'")
            chain.append(f"noise=alls={int(25 * k)}:allf=t:enable='{g}'")
    if plan["vignette"]:
        chain.append("vignette=PI/5")
    if plan["grain"]:
        chain.append("noise=alls=5:allf=t")
    chain.append("format=yuv420p")
    graph.append("[g1]" + ",".join(chain) + "[c0]")
    last = "c0"
    work = Path(an["work"])
    k = 0
    for s in shots:
        if not s["text"]:
            continue
        png = text_png(s["text"], w, h, s["text_position"],
                       work / f"text_{hashlib.sha1((s['text'] + s['text_position'] + str((w, h))).encode()).hexdigest()[:12]}.png")
        inputs += ["-i", str(png)]
        k += 1
        graph.append(f"[{last}][{k}:v]overlay=0:0:format=auto:"
                     f"enable='between(t,{s['start']:.3f},{min(s['end'], s['start'] + 3.0):.3f})'[t{k}]")
        last = f"t{k}"
    from . import brand as brandmod
    bk = brandmod.get(settings.get("brand"))
    wm = brandmod.watermark_png(bk, w, h, work) if bk else None
    if wm:
        inputs += ["-i", str(wm)]
        k += 1
        x, y = brandmod.watermark_xy(bk, w, h)
        graph.append(f"[{last}][{k}:v]overlay={x}:{y}[wm]")
        last = "wm"
    graph.append(f"[{last}]format=yuv420p[out]")

    keep = an["has_audio"] and plan["original_sound"] == "keep"
    has_music = bool(music and Path(music).exists())
    amap: list[str]
    fix = settings.get("audio_fix", "on") != "off"
    from .render import audio_graph
    if has_music:
        inputs += ["-ss", f"{float(settings.get('music_start') or 0):.3f}", "-i", str(music)]
        mi = k + 1
        fade = min(0.8, dur / 4)
        fo = f"afade=t=out:st={max(0.0, dur - fade):.3f}:d={fade:.3f}"
        graph.append(audio_graph("0:a" if keep else None, f"{mi}:a", fo, fix, (0.45 if fix else 0.35) if keep else 1.0))
        amap = ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"]
    elif keep and fix:
        graph.append(audio_graph("0:a", None, "", True, 1.0))
        amap = ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"]
    elif keep:
        amap = ["-map", "0:a", "-c:a", "aac", "-b:a", "192k"]
    else:
        amap = ["-an"]

    if out_dir is not None:
        out_dir = Path(out_dir)
        out = out_dir / f"{out_name or src.stem + '_finished'}.mp4"
    else:
        out_dir = src.parent
    try:
        if out_dir == src.parent:
            out = _free_name(out_dir / f"{src.stem}_finished.mp4")
        out.touch()
        out.unlink()
    except OSError:
        out_dir = config.WORK_DIR / "finished"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = _free_name(out_dir / f"{src.stem}_finished.mp4")
    args = inputs + ["-filter_complex", ";".join(graph), "-map", "[out]"] + amap + [
        *config.video_enc(w, h),
        "-t", f"{dur:.3f}", "-movflags", "+faststart", str(out)]
    config.run_ffmpeg_progress(args, dur, lambda f: progress("Rendering the finished video", 0.25 + 0.7 * f),
                               what="Finishing the video")
    if bk and bk["outro"]["on"]:   # append the end card (music/sound fades out under it)
        progress("Adding the outro card", 0.96)
        oc = brandmod.render_outro(bk, w, h, fps, work / f"outro_{w}x{h}.mp4", work,
                                   config.video_enc(w, h) + ["-r", str(fps), "-an"])
        tmp = out.with_name(out.stem + "_tmp.mp4")
        out.replace(tmp)
        od = bk["outro"]["duration"]
        has_a = amap != ["-an"]
        g = "[0:v][1:v]concat=n=2:v=1:a=0[v]" + (f";[0:a]apad=pad_dur={od:.3f}[a]" if has_a else "")
        config.run_ffmpeg_checked(["-i", str(tmp), "-i", str(oc), "-filter_complex", g, "-map", "[v]"]
                                  + (["-map", "[a]", "-c:a", "aac", "-b:a", "192k"] if has_a else ["-an"])
                                  + [*config.video_enc(w, h), "-movflags", "+faststart", str(out)],
                                  what="Adding the outro card", timeout=3600)
        tmp.unlink(missing_ok=True)
    (work / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    progress("Done", 1.0)
    return {"video": str(out), "out_dir": str(out_dir), "size": [w, h]}
