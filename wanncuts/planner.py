"""Turn the culled shots + the user's prompt into an edit plan.

The plan is produced by Claude (it sees contact sheets of the kept shots), or by
a simple built-in planner when no API key is set. Either way the plan is then
validated against what the footage can really supply.
"""
from __future__ import annotations

import base64
import io
import json
import re
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

from . import config

API_URL = "https://api.anthropic.com/v1/messages"
MOTIONS = ["none", "zoom_in", "zoom_out", "pan_left", "pan_right", "pan_up", "pan_down", "punch_in", "push"]
TRANSITIONS = ["cut", "flash", "dip_black", "whip_left", "whip_right", "zoom_blur", "blur", "light_leak"]
EFFECTS = ["none", "rgb_split", "shake", "glitch", "freeze"]
STRENGTHS = ["subtle", "medium", "strong"]
STRENGTH_K = {"subtle": 0.55, "medium": 1.0, "strong": 1.6}

COLOR_SCHEMA = {
    "type": "object",
    "description": "Optional color correction for this one shot, on top of the overall look. Each value from -1 to 1, "
                   "0 or missing = unchanged. Use it to match a shot to its neighbours or to fix one that is too "
                   "dark, too warm, too dull...",
    "properties": {k: {"type": "number", "minimum": -1, "maximum": 1, "description": d} for k, d in (
        ("exposure", "Brightness: -1 much darker, 1 much brighter."),
        ("contrast", "-1 flatter, 1 punchier."),
        ("saturation", "-1 nearly black and white, 1 much more colorful."),
        ("warmth", "-1 cooler/bluer, 1 warmer/more orange."))},
}


def norm_color(c) -> dict | None:
    """Keep only valid, non-zero color values (clamped to -1..1)."""
    if not isinstance(c, dict):
        return None
    out = {}
    for k in COLOR_SCHEMA["properties"]:
        try:
            v = max(-1.0, min(1.0, float(c.get(k) or 0)))
        except Exception:
            continue
        if abs(v) >= 0.02:
            out[k] = round(v, 2)
    return out or None


def color_filters(c: dict | None, window: tuple[float, float] | None = None) -> list[str]:
    """ffmpeg filters for one shot's color correction; `window` limits it to a time range."""
    if not c:
        return []
    en = f":enable='between(t,{window[0]:.3f},{window[1] - 0.001:.3f})'" if window else ""
    out = []
    e, ct, sa, wa = (c.get(k, 0.0) for k in ("exposure", "contrast", "saturation", "warmth"))
    if e or ct or sa:
        out.append(f"eq=gamma={1 + 0.45 * e:.3f}:brightness={0.04 * e:.3f}:contrast={1 + 0.3 * ct:.3f}"
                   f":saturation={max(0.0, 1 + 0.6 * sa):.3f}{en}")
    if wa:
        a, b = 0.12 * wa, -0.12 * wa
        out.append(f"colorbalance=rs={a:.3f}:rm={a:.3f}:rh={a / 2:.3f}:bs={b:.3f}:bm={b:.3f}:bh={b / 2:.3f}{en}")
    return out


def color_text(c: dict | None) -> str:
    if not c:
        return ""
    names = {"exposure": ("darker", "brighter"), "contrast": ("flatter", "punchier"),
             "saturation": ("less color", "more color"), "warmth": ("cooler", "warmer")}
    return ", ".join(names[k][v > 0] for k, v in c.items())
RAMPS = ["none", "fast_to_slow", "slow_to_fast"]
LOOKS = ["natural", "punchy", "cinematic", "warm", "cool", "moody", "bw", "gym"]
RAMP_COST = 1.5  # a ramped shot can use up to 1.5x the source of a constant-speed one
MAX_CANDIDATES = 160

PLAN_TOOL = {
    "name": "submit_edit_plan",
    "description": "Submit the final edit decision list for the video.",
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Short working title for the edit."},
            "look": {"type": "string", "enum": LOOKS, "description": "Overall color grade. Use \"gym\" only for gym/fitness footage."},
            "vignette": {"type": "boolean"},
            "grain": {"type": "boolean"},
            "intensity": {"type": "string", "enum": STRENGTHS,
                          "description": "Default strength of transitions and effects for the whole edit."},
            "shots": {
                "type": "array",
                "description": "Shots in playback order.",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": "Candidate ID exactly as labelled, e.g. P012 or V03a."},
                        "duration": {"type": "number", "description": "Seconds this shot stays on screen."},
                        "speed": {"type": "number", "description": "Videos only. 1 = real time, 2 = double speed, 0.5 = slow motion."},
                        "ramp": {"type": "string", "enum": RAMPS, "description": "Videos only. Speed ramp inside the shot."},
                        "start_offset": {"type": "number", "description": "Videos only. Seconds to skip from the start of the candidate segment."},
                        "motion": {"type": "string", "enum": MOTIONS, "description": "Camera move added in the edit."},
                        "transition": {"type": "string", "enum": TRANSITIONS, "description": "How this shot comes in."},
                        "effect": {"type": "string", "enum": EFFECTS},
                        "strength": {"type": "string", "enum": STRENGTHS,
                                     "description": "Optional. Strength of this shot's transition and effect, overriding the edit's intensity."},
                        "color": COLOR_SCHEMA,
                        "text": {"type": "string", "description": "Optional short on-screen text (max ~4 words)."},
                        "cutaways": {"type": "array", "description": "SPEECH shots only. B-roll shown over the voice: the speech keeps playing while these shots are on screen.",
                                     "items": {"type": "object", "properties": {
                                         "id": {"type": "string", "description": "A photo or video candidate ID (not a SPEECH ID)."},
                                         "at": {"type": "number", "description": "Seconds into the speech shot when the cutaway starts."},
                                         "duration": {"type": "number"},
                                         "motion": {"type": "string", "enum": MOTIONS}},
                                         "required": ["id", "at", "duration"]}},
                        "text_position": {"type": "string", "enum": ["top", "center", "bottom"]},
                        "before_after_with": {"type": "string", "description": "Optional. ID of the AFTER shot. This shot is then shown as BEFORE and wipes to that shot."},
                    },
                    "required": ["id", "duration"],
                },
            },
            "before_after_labels": {"type": "array", "items": {"type": "string"},
                                    "description": "Two labels for a before/after shot in the prompt's language, e.g. [\"BEFORE\", \"AFTER\"]."},
            "notes": {"type": "string", "description": "2-4 sentences for the editor: what you built and why."},
            "caption": {"type": "string", "description": "A ready-to-post Instagram/TikTok caption for this video (1-3 short lines, in the language of the user's prompt, at most 2 emojis, end with a call to action if it fits)."},
            "hashtags": {"type": "array", "items": {"type": "string"}, "description": "8-15 relevant hashtags without the # sign, mixing broad and niche/local ones."},
            "cover": {"type": "object", "description": "Cover image (thumbnail) for the post.",
                      "properties": {"at": {"type": "number", "description": "Second in the final video with the most striking frame."},
                                     "title": {"type": "string", "description": "2-5 word title drawn big on the cover, in the language of the prompt."}}},
        },
        "required": ["title", "look", "shots", "notes"],
    },
}

SYSTEM = """You are a short-form video editor who cuts Reels and TikToks. You are given contact sheets of pre-selected photos and video segments from one shoot, each labelled with an ID, plus a manifest with details. Build the edit the user asks for by calling submit_edit_plan.

How the tool renders your plan:
- Shots play in the order you list them. Photos get a camera move (motion); videos can be sped up, slowed, or ramped.
- A video candidate is a ~3 s window, but the manifest says how much more footage follows it in the same clip; duration x speed may run into that extra footage.
- Slow motion (speed below 1) only looks smooth on clips listed as 50 fps or more.
- transition (how a shot comes in; the end of the previous shot is animated to match):
  "cut" is the default and should stay the most common. "flash": quick white flash, good on beat drops and reveals. "dip_black": soft fade through black for a change of chapter. "whip_left" / "whip_right": fast camera whip with motion blur, energetic, good between two action shots. "zoom_blur": punchy zoom-through with blur, good for reveals. "blur": soft blur in and out, calm and dreamy. "light_leak": warm orange glow passing over the cut, cinematic.
- effect: "rgb_split": short chromatic split as the shot starts. "shake": camera shake for impact moments. "glitch": a few digital glitch bursts. "freeze": the video freezes partway with a small flash (videos only), good to stop on a key moment. Effects are accents: a few shots at most, never on all.
- intensity (whole edit) and strength (one shot): "subtle", "medium" or "strong". Calm or cinematic edits use subtle; hype edits medium; strong only when asked. If the user says effects are too much, lower intensity and use fewer effects.
- look is the grade for the whole edit. color corrects one shot on top of it (exposure, contrast, saturation, warmth): use it to make shots match each other or when the user asks to change one clip's color. Small values (0.1-0.4) are usually enough.
- before_after_with makes one combined before -> after wipe shot with BEFORE / AFTER labels. Give that shot 2.5-4 s. Pick two shots with similar framing where the difference is obvious. The manifest's "min" column is minutes since the shoot started: early = before, late = after. Always confirm with what you see in the thumbnails.
- text is drawn large and bold. Keep it rare and short. Match the language of the user's prompt.

SPEECH (when the manifest lists SPEECH candidates, S01, S02...): these are phrases actually said in the videos, transcribed, with their own sound. They are not on the contact sheets; read what they say.
- A SPEECH shot always plays at real speed for its full length with its sound (its duration and speed are fixed); you choose which phrases to use and in which order. Leave out filler, repetition, false starts and weak phrases.
- Takes: people often say the same line several times in a row. Use only ONE take of each line: the last complete, clean one (the speaker usually repeats a line because the earlier take had a mistake), unless the prompt says otherwise. Never use two takes of the same line.
- Jump cuts between two phrases of the same speaker are fine and normal for talking videos; the editor hides them with a slight alternating zoom ("push" = a fixed tighter framing). You can set motion "push" yourself on speaker shots, or leave it to the editor.
- Build the story from what is said: open on the strongest, most intriguing line as the hook (even if it was said later), then the message, and end on a clear line or call to action.
- Use cutaways to show what is being talked about: when someone says "on enlève les contaminants", cut away to the shot that shows it while the voice continues. Keep the speaker visible at the start of a phrase and for emotional or important lines. Cutaways are usually 0.8-2.5 s.
- Between speech shots you can still place regular shots (no voice) as breathers or transitions, but keep the talking flowing.
- Put on-screen text only for key words or numbers that are said, in the language spoken.

Editing rules:
- Use only IDs that appear on the sheets. Do not reuse an ID unless the user asks for a callback or there is too little footage.
- Open with the strongest, most eye-catching shot in the first second. End on a clear payoff.
- Vary shot lengths. Fast, dynamic edits sit around 0.3-1.2 s per shot; cinematic edits around 1.5-3 s. Prefer video over photos when both show the same moment; photo bursts work well as rapid 0.2-0.4 s runs.
- Follow the story of the shoot unless told otherwise.
- Respect the target length. If music timing is given, make durations multiples of the half-beat.
- If a reference video is described, match its pacing, shot count, and feel, not its content."""


def _font(size: int) -> ImageFont.FreeTypeFont:
    for cand in [config.FONT_PATH, "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/segoeuib.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]:
        try:
            return ImageFont.truetype(str(cand), size)
        except Exception:
            continue
    return ImageFont.load_default()


def build_contact_sheets(items: list[dict], thumbs_dir: Path, cols: int = 5, rows: int = 4,
                         tile: int = 250) -> list[bytes]:
    bar = 30
    font = _font(22)
    sheets = []
    per = cols * rows
    for s in range(0, len(items), per):
        chunk = items[s:s + per]
        r = (len(chunk) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * tile, r * (tile + bar)), (18, 18, 18))
        d = ImageDraw.Draw(sheet)
        for k, it in enumerate(chunk):
            x, y = (k % cols) * tile, (k // cols) * (tile + bar)
            label = it["id"] + ("  video" if it["kind"] == "video" else "")
            d.rectangle([x, y, x + tile - 1, y + bar - 1], fill=(250, 210, 40) if it["kind"] == "video" else (240, 240, 240))
            d.text((x + 8, y + 2), label, fill=(0, 0, 0), font=font)
            try:
                with Image.open(thumbs_dir / it["thumb"]) as th:
                    th = th.convert("RGB")
                    th.thumbnail((tile - 4, tile - 4))
                    sheet.paste(th, (x + (tile - th.width) // 2, y + bar + (tile - th.height) // 2))
            except Exception:
                pass
        buf = io.BytesIO()
        sheet.save(buf, "JPEG", quality=80)
        sheets.append(buf.getvalue())
    return sheets


def _orient(it: dict) -> str:
    if not it.get("w") or not it.get("h"):
        return "?"
    r = it["w"] / it["h"]
    return "landscape" if r > 1.15 else "portrait" if r < 0.87 else "square"


def manifest(items: list[dict]) -> str:
    lines = ["ID | type | orientation | min | quality | details"]
    for it in items:
        tag = f' | shows: {it["tag"]}' if it.get("tag") else ""
        if it.get("speech"):
            lines.append(f'{it["id"]} | SPEECH {it["end"] - it["start"]:.1f}s | {_orient(it)} | {it["minute"]} | | '
                         f'says: "{it["text"]}" (same clip as {it.get("source_id", "?")})')
        elif it["kind"] == "photo":
            lines.append(f'{it["id"]} | photo | {_orient(it)} | {it["minute"]} | {it["score"]:.2f} |{tag}')
        else:
            extra = max(0.0, it["src_duration"] - it["end"])
            mo = "low" if it["motion"] < 0.012 else "medium" if it["motion"] < 0.05 else "high"
            lines.append(f'{it["id"]} | video {it["end"] - it["start"]:.1f}s | {_orient(it)} | {it["minute"]} | '
                         f'{it["score"]:.2f} | {extra:.1f}s more footage after it, {it.get("fps") or 30:.0f} fps, {mo} motion{tag}')
    return "\n".join(lines)


def candidates(project: dict) -> list[dict]:
    kept = [i for i in project["items"] if i.get("keep") and not i.get("speech")]
    if len(kept) > MAX_CANDIDATES:
        kept = sorted(sorted(kept, key=lambda x: -x["score"])[:MAX_CANDIDATES], key=lambda x: x["time"])
    spoken = [i for i in project["items"] if i.get("keep") and i.get("speech")]
    return sorted(kept + spoken, key=lambda x: x["time"])


def _brief(prompt: str, settings: dict, reference: dict | None, beats: dict | None, items: list[dict]) -> str:
    w, h = config.ASPECTS[settings["aspect"]]
    parts = [f"USER PROMPT:\n{prompt.strip()}", f"OUTPUT: {settings['aspect']} ({w}x{h}), {config.FPS} fps."]
    tl = settings.get("length") or "auto"
    parts.append("TARGET LENGTH: " + ("your call, typically 15-35 s unless the prompt says otherwise."
                                      if tl == "auto" else f"about {tl} seconds."))
    if beats:
        hb = beats["interval"] / 2
        parts.append(f"MUSIC: {beats['bpm']} BPM. One beat = {beats['interval']:.3f} s, half-beat = {hb:.3f} s. "
                     f"Track length {beats['duration']:.0f} s.")
    else:
        parts.append("MUSIC: none supplied; the editor adds sound later. Still cut with a steady rhythm.")
    if settings.get("clip_sound") == "keep":
        parts.append("CLIP SOUND: kept. A video shot keeps its original sound only at speed 1 with no ramp. "
                     "If a clip shows someone talking to the camera, use speed 1 and let it run long enough to follow.")
    if reference:
        parts.append("REFERENCE VIDEO (match pacing/feel, not content): "
                     f"{reference['duration']} s, {reference['shots']} shots, median shot {reference['median_shot']} s, "
                     f"opening third averages {reference['pace_start']} s/shot, closing third {reference['pace_end']} s/shot, "
                     f"shot lengths in order: {reference['shot_lengths']}. Saturation {reference['saturation']}, "
                     f"brightness {reference['brightness']}, contrast {reference['contrast']} (0-1 scales)."
                     + (f" Music about {reference['bpm']} BPM." if reference.get("bpm") else ""))
    ids = {i["id"] for i in items}
    pairs = [p for p in (settings.get("pairs") or []) if p["before"] in ids and p["after"] in ids]
    if pairs:
        if settings.get("revising"):
            parts.append("BEFORE/AFTER PAIRS found during the cull (same subject, matching angle). These are only "
                         "suggestions: keep the pair of the CURRENT PLAN unless the new feedback asks to change it:\n"
                         + "\n".join(f'- {p["subject"]}: before {p["before"]}, after {p["after"]}' for p in pairs))
        else:
            parts.append("BEFORE/AFTER PAIRS found during the cull (same subject, matching angle). Use these for "
                         "before_after_with when the prompt asks for a before and after:\n"
                         + "\n".join(f'- {p["subject"]}: before {p["before"]}, after {p["after"]}' for p in pairs))
    used = settings.get("used_pairs") or []
    if used:
        parts.append("BEFORE/AFTER PAIRS ALREADY USED IN EARLIER VERSIONS (oldest first; the last one is in the "
                     "current plan): " + "; ".join(f"{a} -> {b}" for a, b in used)
                     + ". Keep the current pair unless the feedback asks for a different one. When the user asks "
                       "for another or a different pair, pick one that is NOT in this list.")
    if any(i.get("speech") for i in items):
        order = settings.get("story_order") or "auto"
        if order == "recorded":
            parts.append("ORDER OF WHAT'S SAID: keep the SPEECH phrases in the order they were recorded (S01, S02... "
                         "go in recording order). Do not move a later line to the start as a hook. Still drop "
                         "repeated takes, false starts and filler.")
        elif order == "script" and (settings.get("script") or "").strip():
            parts.append("ORDER OF WHAT'S SAID: follow the user's SCRIPT below, line by line, in its order. For each "
                         "line, find the SPEECH phrase(s) that say it (the wording can differ a little) and use the best "
                         "take (usually the last complete one). Skip script lines nobody said and mention them in notes. "
                         "Do not add phrases that are not in the script unless they clearly belong.\nSCRIPT:\n"
                         + settings["script"].strip())
    if settings.get("style"):
        from . import styles
        st = styles.get(settings["style"])
        if st:
            parts.append(styles.brief(st))
    if settings.get("variation_note"):
        parts.append(settings["variation_note"])
    parts.append(f"CANDIDATES ({len(items)}), in shooting order:\n{manifest(items)}")
    return "\n\n".join(parts)


USAGE: list[dict] = []   # calls made during the current job (reset by the app when a job starts)


def _record_usage(model: str, u: dict) -> None:
    tin = int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) \
        + int(u.get("cache_creation_input_tokens") or 0)
    tout = int(u.get("output_tokens") or 0)
    cost = config.call_cost(model, tin, tout)
    USAGE.append({"model": model, "in": tin, "out": tout, "cost": cost})
    if cost:
        try:
            cfg = config.load_config()
            config.save_config({"spent_usd": round(float(cfg.get("spent_usd") or 0) + cost, 4)})
        except Exception:
            pass


def call_claude(api_key: str, model: str, content: list[dict], tool: dict | None = None,
                system: str | None = None) -> dict:
    tool = tool or PLAN_TOOL
    base = {"model": model, "max_tokens": 8000, "tools": [tool],
            "messages": [{"role": "user", "content": content}]}
    sysmsg = system or SYSTEM
    forced = {"type": "tool", "name": tool["name"]}
    nudge = (f"\n\nYou must respond by calling the `{tool['name']}` tool exactly once, "
             "with the complete result. Do not answer in plain text.")

    def post(body: dict):
        try:
            return requests.post(API_URL, json=body, timeout=300, headers={
                "x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        except requests.RequestException as e:
            raise RuntimeError(f"Could not reach the Claude API: {e}") from e

    def err(r) -> str:
        try:
            return r.json().get("error", {}).get("message", r.text[:300])
        except Exception:
            return r.text[:300]

    # Some newer models refuse a forced tool_choice; fall back to "auto" plus an explicit instruction.
    r = post({**base, "system": sysmsg, "tool_choice": forced})
    if r.status_code == 400 and "tool_choice" in err(r):
        r = post({**base, "system": sysmsg + nudge, "tool_choice": {"type": "auto"}})
    if r.status_code != 200:
        msg = err(r)
        if r.status_code == 401:
            msg = "The API key was rejected. Check it in Settings."
        raise RuntimeError(f"Claude API error ({r.status_code}): {msg}")
    _record_usage(model, r.json().get("usage") or {})
    for block in r.json().get("content", []):
        if block.get("type") == "tool_use" and block.get("name") == tool["name"]:
            return block["input"]
    raise RuntimeError("Claude did not return an edit plan. Try again.")


def _img_block(data: bytes) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.b64encode(data).decode("ascii")}}


def history_text(history: list[str] | None) -> str:
    h = [x.strip() for x in (history or []) if x and x.strip()]
    if not h:
        return ""
    return ("\n\nEARLIER CHANGES THE USER ASKED FOR, oldest first. They still apply unless the new feedback says "
            "otherwise, so keep them all:\n" + "\n".join(f"{k + 1}. {x}" for k, x in enumerate(h[-15:])))


def make_plan(project: dict, prompt: str, settings: dict, reference: dict | None, beats: dict | None,
              previous: dict | None = None, feedback: str = "", history: list[str] | None = None,
              used_pairs: list | None = None) -> dict:
    items = candidates(project)
    if not items:
        raise ValueError("No shots are selected. Keep at least a few shots first.")
    cfg = config.load_config()
    if not cfg.get("api_key"):
        plan = fallback_plan(items, prompt, settings, beats, reference)
        plan["planner"] = "built-in (no API key)"
        return plan
    thumbs = config.project_dir(project["folder"]) / "thumbs"
    content: list[dict] = []
    for n, sheet in enumerate(build_contact_sheets([i for i in items if not i.get("speech")], thumbs)):
        content.append({"type": "text", "text": f"Contact sheet {n + 1}:"})
        content.append(_img_block(sheet))
    if reference and reference.get("frames"):
        content.append({"type": "text", "text": "Stills from the reference video (style only):"})
        for f in reference["frames"][:8]:
            try:
                content.append(_img_block(Path(f).read_bytes()))
            except Exception:
                pass
    text = _brief(prompt, {**settings, "pairs": project.get("pairs"), "revising": bool(previous),
                           "used_pairs": used_pairs or []}, reference, beats, items)
    if previous:
        slim = {k: previous.get(k) for k in ("title", "look", "vignette", "grain", "intensity", "notes",
                                             "before_after_labels")}
        slim["shots"] = [{k: s.get(k) for k in ("id", "duration", "speed", "ramp", "start_offset", "motion",
                                                 "transition", "effect", "strength", "color", "text", "text_position", "cutaways",
                                                 "speech_from", "speech_dur", "voice",
                                                 "before_after_with") if s.get(k) not in (None, "")}
                         for s in previous.get("shots", [])]
        text += ("\n\nCURRENT PLAN (already rendered and reviewed):\n" + json.dumps(slim, ensure_ascii=False)
                 + history_text(history)
                 + f"\n\nNEW FEEDBACK - revise the plan accordingly and keep everything that was not criticised "
                   f"(texts, labels, language, look, timing):\n{feedback.strip()}")
    content.append({"type": "text", "text": text})
    plan = call_claude(cfg["api_key"], cfg.get("model") or config.MODELS[0], content)
    if previous:  # never lose settings Claude did not mention again
        for k in ("before_after_labels", "look", "vignette", "grain", "title", "intensity"):
            if plan.get(k) in (None, "", []) and previous.get(k) not in (None, "", []):
                plan[k] = previous[k]
    plan["planner"] = cfg.get("model") or config.MODELS[0]
    return plan


# ------------------------------------------------------------ offline plan

def fallback_plan(items: list[dict], prompt: str, settings: dict, beats: dict | None,
                  reference: dict | None) -> dict:
    """Keyword-driven planner used when no API key is set. It cannot see the images."""
    spoken = [i for i in items if i.get("speech")]
    if spoken:   # talking video: the phrases in the order they were said, B-roll in between
        tl = settings.get("length") or "auto"
        target = float(tl) if str(tl).replace(".", "").isdigit() else 45.0
        broll = [i for i in items if not i.get("speech")]
        shots, t, b = [], 0.0, 0
        for k, sp in enumerate(spoken):
            d = sp["end"] - sp["start"]
            if t + d > target and shots:
                break
            sh = {"id": sp["id"], "transition": "cut"}
            if broll and d > 2.4 and k % 2 == 1:
                sh["cutaways"] = [{"id": broll[b % len(broll)]["id"], "at": round(d * 0.35, 2), "duration": round(min(2.0, d * 0.4), 2)}]
                b += 1
            shots.append(sh)
            t += d
        return {"title": "Talking edit", "look": "natural", "vignette": False, "grain": False,
                "notes": "Built without Claude: the spoken phrases in their original order, with some B-roll over the voice. "
                         "Add an API key for an edit that picks the best lines and matches the images to what is said.",
                "shots": shots}
    p = prompt.lower()
    fast = bool(re.search(r"fast|dynamic|hype|energ|tiktok|reel|quick|rapide|dynami", p))
    slow = bool(re.search(r"cinematic|calm|slow|chill|smooth|cin[ée]ma|lent", p))
    base = 0.7 if fast and not slow else 2.0 if slow else 1.1
    if reference and reference.get("median_shot"):
        base = float(min(3.0, max(0.3, reference["median_shot"])))
    tl = settings.get("length") or "auto"
    target = float(tl) if str(tl).replace(".", "").isdigit() else (20.0 if base < 1 else 30.0)
    want_ba = bool(re.search(r"before.{0,12}after|avant.{0,12}apr", p))

    photos = [i for i in items if i["kind"] == "photo"]
    ba = None
    pool = list(items)
    if want_ba and len(photos) >= 2:
        k = max(1, len(photos) // 6)
        before = max(photos[:k], key=lambda x: x["score"])
        after = max(photos[-k:], key=lambda x: x["score"])
        if before is not after:
            ba = (before, after)
            pool = [i for i in pool if i is not before and i is not after]
    budget = target - (3.2 if ba else 0)
    n = int(max(3, min(len(pool), round(budget / base))))
    ranked = sorted(pool, key=lambda x: -(x["score"] + (0.15 if x["kind"] == "video" else 0)))[:n]
    ranked.sort(key=lambda x: x["time"])
    hero = max(ranked, key=lambda x: x["score"] + (0.2 if x["kind"] == "video" else 0)) if ranked else None
    if hero and fast:
        ranked.remove(hero)
        ranked.insert(0, hero)
    moves = ["zoom_in", "pan_right", "zoom_out", "pan_left", "punch_in"]
    shots = []
    for k, it in enumerate(ranked):
        pattern = [1.0, 0.6, 0.6, 1.4, 0.8, 0.5, 0.5, 1.2] if fast else [1.0, 1.25, 0.85, 1.0]
        d = base * pattern[k % len(pattern)]
        s = {"id": it["id"], "duration": round(d, 2), "transition": "cut", "effect": "none"}
        if it["kind"] == "video":
            s["speed"] = 2.0 if fast and it["motion"] < 0.03 else 1.0
            s["motion"] = "punch_in" if fast and k % 3 == 0 else "none"
            if fast and k % 5 == 2:
                s["ramp"] = "fast_to_slow"
        else:
            s["motion"] = moves[k % len(moves)]
        if fast and k and k % 4 == 0:
            s["transition"] = "flash"
        shots.append(s)
    if ba:
        shots.append({"id": ba[0]["id"], "duration": 3.2, "before_after_with": ba[1]["id"],
                      "transition": "flash", "motion": "zoom_in"})
    return {"title": "WannCuts edit", "look": "punchy" if fast else "cinematic" if slow else "natural",
            "before_after_labels": ["AVANT", "APRÈS"] if "avant" in p else ["BEFORE", "AFTER"],
            "vignette": slow, "grain": False, "shots": shots,
            "notes": "Built with the offline planner (no API key set): shots were ordered by time and "
                     "quality using keywords from your prompt. It cannot see the images, so add a Claude "
                     "API key in Settings for edits that really follow your prompt."}


# --------------------------------------------------------------- validation

def _num(v, default, lo, hi):
    try:
        return float(min(hi, max(lo, float(v))))
    except Exception:
        return default


def expand_speech(shots: list[dict], by_id: dict) -> list[dict]:
    """Turn SPEECH shots with cutaways into a flat list: pieces of the speaker (speech_from/speech_dur)
    and cutaways that carry the voice underneath (voice = {seg, from}). Flat lists pass through."""
    out = []
    for raw in shots:
        it = by_id.get(str(raw.get("id", "")).strip())
        if not (it and it.get("speech")) or "speech_from" in raw:
            out.append(raw)
            continue
        total = it["end"] - it["start"]
        cuts = []
        for c in raw.get("cutaways") or []:
            ci = by_id.get(str(c.get("id", "")).strip())
            if not ci or ci.get("speech"):
                continue
            a = _num(c.get("at"), 0.0, 0.0, total)
            d = _num(c.get("duration"), 1.2, 0.3, total)
            cuts.append((a, min(total, a + d), c))
        cuts.sort(key=lambda x: x[0])
        base = {k: v for k, v in raw.items() if k != "cutaways"}
        t, first = 0.0, True
        for a, b, c in cuts:
            a = max(a, t)
            if b - a < 0.3:
                continue
            if a - t >= 0.25:
                out.append(dict(base, speech_from=round(t, 3), speech_dur=round(a - t, 3),
                                **({} if first else {"transition": "cut", "text": ""})))
                first = False
            out.append({"id": c["id"], "motion": c.get("motion") or "none", "duration": round(b - a, 3),
                        "transition": base.get("transition", "cut") if first else "cut",
                        "voice": {"seg": it["id"], "from": round(a, 3)}})
            first = False
            t = b
        if total - t >= 0.25 or first:
            out.append(dict(base, speech_from=round(t, 3), speech_dur=round(total - t, 3),
                            **({} if first else {"transition": "cut", "text": ""})))
        elif out and t < total:   # a sliver left: let the last cutaway carry it
            out[-1]["duration"] = round(out[-1]["duration"] + (total - t), 3)
    return out


def normalize_plan(plan: dict, project: dict, settings: dict, beats: dict | None) -> dict:
    """Resolve IDs to files and make every shot something the renderer can deliver."""
    by_id = {i["id"]: i for i in project["items"]}
    fps = config.FPS
    out_shots = []
    warnings = []
    for raw in expand_speech(plan.get("shots", []), by_id):
        it = by_id.get(str(raw.get("id", "")).strip())
        if not it:
            warnings.append(f"Skipped unknown shot id {raw.get('id')!r}.")
            continue
        if it.get("speech"):   # the speaker: fixed length, real speed, with its sound
            total = it["end"] - it["start"]
            f0 = _num(raw.get("speech_from"), 0.0, 0.0, max(0.0, total - 0.1))
            d = _num(raw.get("speech_dur"), total - f0, 0.1, total - f0)
            s = {"id": it["id"], "kind": "video", "path": it["path"], "name": it["name"],
                 "luma": it.get("luma", 0.45), "thumb": it.get("thumb"), "duration": d, "lock": True,
                 "motion": raw.get("motion") if raw.get("motion") in MOTIONS else "none",
                 "transition": raw.get("transition") if raw.get("transition") in TRANSITIONS else "cut",
                 "effect": raw.get("effect") if raw.get("effect") in ("none", "rgb_split", "glitch") else "none",
                 "strength": raw.get("strength") if raw.get("strength") in STRENGTHS else None,
                 "color": norm_color(raw.get("color")),
                 "text": str(raw.get("text") or "").strip()[:60],
                 "text_position": raw.get("text_position") if raw.get("text_position") in ("top", "center", "bottom") else "bottom",
                 "speed": 1.0, "ramp": "none", "hdr": bool(it.get("hdr")), "min_speed": 1.0,
                 "src_in": round(it["start"] + f0, 3), "speech_from": round(f0, 3), "speech_dur": round(d, 3),
                 "audio": {"path": it["path"], "src_in": round(it["start"] + f0, 3)}, "said": it.get("text", "")}
            out_shots.append(s)
            continue
        voice = raw.get("voice") if isinstance(raw.get("voice"), dict) else None
        seg = by_id.get(str((voice or {}).get("seg", ""))) if voice else None
        s = {"id": it["id"], "kind": it["kind"], "path": it["path"], "name": it["name"],
             "luma": it.get("luma", 0.45), "thumb": it.get("thumb"),
             "duration": _num(raw.get("duration"), 1.0, 0.15, 8.0),
             "motion": raw.get("motion") if raw.get("motion") in MOTIONS else None,
             "transition": raw.get("transition") if raw.get("transition") in TRANSITIONS else "cut",
             "effect": raw.get("effect") if raw.get("effect") in EFFECTS else "none",
             "strength": raw.get("strength") if raw.get("strength") in STRENGTHS else None,
             "color": norm_color(raw.get("color")),
             "text": str(raw.get("text") or "").strip()[:60],
             "text_position": raw.get("text_position") if raw.get("text_position") in ("top", "center", "bottom") else "bottom",
             "speed": 1.0, "ramp": "none"}
        if s["motion"] is None:
            s["motion"] = "zoom_in" if it["kind"] == "photo" else "none"
        partner = by_id.get(str(raw.get("before_after_with") or "").strip())
        if s["effect"] == "freeze" and it["kind"] != "video":
            s["effect"] = "none"
        if partner and partner is not it:
            s["after"] = {"id": partner["id"], "kind": partner["kind"], "path": partner["path"],
                          "luma": partner.get("luma", 0.45), "hdr": partner.get("hdr", False),
                          "src_in": partner.get("start", 0.0)}
            s["duration"] = max(2.4, s["duration"])
            s["speed"], s["ramp"], s["effect"] = 1.0, "none", "none"
        if seg and seg.get("speech"):   # B-roll over the voice: length fixed by the speech underneath
            f0 = _num(voice.get("from"), 0.0, 0.0, seg["end"] - seg["start"])
            s["lock"] = True
            s["voice"] = {"seg": seg["id"], "from": round(f0, 3)}
            s["audio"] = {"path": seg["path"], "src_in": round(seg["start"] + f0, 3)}
            s["effect"] = "none" if s["effect"] == "freeze" else s["effect"]
            s.pop("after", None)
        if it["kind"] == "video":
            s["hdr"] = bool(it.get("hdr"))
            src_fps = it.get("fps") or 30.0
            min_speed = 0.25 if src_fps >= 100 else 0.5 if src_fps >= 50 else 1.0
            s["min_speed"] = min_speed
            if "after" not in s:
                s["speed"] = _num(raw.get("speed"), 1.0, min_speed, 8.0)
                s["ramp"] = raw.get("ramp") if raw.get("ramp") in RAMPS else "none"
            seg_len = it["end"] - it["start"]
            off = _num(raw.get("start_offset"), 0.0, 0.0, max(0.0, seg_len - 0.3))
            s["src_in"] = round(it["start"] + off, 3)
            avail = max(0.0, it["src_duration"] - s["src_in"] - 0.08)
            cost = s["speed"] * (RAMP_COST if s["ramp"] != "none" else 1.0)
            if "after" not in s and not s.get("lock") and s["duration"] * cost > avail:
                s["duration"] = avail / cost
            if s["duration"] < 0.15:
                warnings.append(f"Dropped {it['id']}: not enough footage.")
                continue
        out_shots.append(s)
    if not out_shots:
        raise ValueError("The plan contains no usable shots.")

    # snap cuts to the music grid
    if beats:
        step = beats["interval"] / 2
        if step < 0.2:
            step = beats["interval"]
        origin = float(settings.get("music_start") or 0.0)
        phase = (beats["first_beat"] - origin) % step
        t = 0.0
        for s in out_shots:
            if s.get("lock"):   # speech keeps its natural timing
                t += s["duration"]
                continue
            end = t + s["duration"]
            snapped = phase + round((end - phase) / step) * step
            while snapped - t < 0.15:
                snapped += step
            s["duration"] = snapped - t  # the renderer holds the last frame if a clip runs short
            t = snapped

    # frame-accurate durations
    t_frames = 0
    for s in out_shots:
        s["frames"] = max(4, int(round(s["duration"] * fps)))
        s["duration"] = s["frames"] / fps
        s["timeline_in"] = round(t_frames / fps, 4)
        t_frames += s["frames"]
    # hide jump cuts: two speaker pieces in a row from the same clip alternate normal / tighter framing
    if settings.get("jump_zoom", True):
        for i in range(1, len(out_shots)):
            a, b = out_shots[i - 1], out_shots[i]
            if not ("said" in a and "said" in b and a["path"] == b["path"]):
                continue
            if a["id"] == b["id"] and abs(a["src_in"] + a["duration"] - b["src_in"]) < 0.05:
                continue   # same phrase continuing, not a cut
            if b["motion"] == "none" and a["motion"] in ("none", "push"):
                b["motion"] = "none" if a["motion"] == "push" else "push"
    for i, s in enumerate(out_shots):
        s["next_transition"] = out_shots[i + 1]["transition"] if i + 1 < len(out_shots) else "end"

    labels = plan.get("before_after_labels")
    if not (isinstance(labels, list) and len(labels) == 2 and all(isinstance(x, str) and x.strip() for x in labels)):
        labels = ["BEFORE", "AFTER"]
    labels = [x.strip()[:14] for x in labels]
    result = {"title": str(plan.get("title") or "WannCuts edit")[:80],
              "look": plan.get("look") if plan.get("look") in LOOKS else "natural",
              "vignette": bool(plan.get("vignette")), "grain": bool(plan.get("grain")),
              "intensity": plan.get("intensity") if plan.get("intensity") in STRENGTHS else "medium",
              "notes": str(plan.get("notes") or ""), "planner": plan.get("planner", ""),
              "before_after_labels": labels,
              "caption": str(plan.get("caption") or "").strip()[:2200],
              "hashtags": [h.strip().lstrip("#").replace(" ", "")[:40] for h in (plan.get("hashtags") or [])
                           if isinstance(h, str) and h.strip()][:20],
              "cover": plan.get("cover") if isinstance(plan.get("cover"), dict) else {},
              "shots": out_shots, "warnings": warnings, "aspect": settings["aspect"],
              "duration": round(t_frames / fps, 3)}
    return result
