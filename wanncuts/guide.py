"""Prompt-guided culling.

After the local scoring, Claude looks at small thumbnails of every usable shot
(one per burst of near-duplicates) and picks the ones the user's brief needs,
tags what each shows, and pairs matching before/after shots.
"""
from __future__ import annotations

import base64

from . import config, planner

MAX_LOOK = 600          # most shots shown to Claude in one cull (about 20 contact sheets)
HARD_REJECT = ("too dark", "blown out")

TOOL = {
    "name": "submit_cull_selection",
    "description": "Submit which shots to keep for the edit, with a short tag for each and any before/after pairs.",
    "input_schema": {
        "type": "object",
        "properties": {
            "picks": {
                "type": "array",
                "description": "Shots to keep, best first.",
                "items": {"type": "object", "properties": {
                    "id": {"type": "string", "description": "ID exactly as labelled, e.g. P012 or V03a."},
                    "tag": {"type": "string", "description": "2-6 words saying what the shot shows, e.g. 'front left wheel, dirty'."}},
                    "required": ["id", "tag"]},
            },
            "pairs": {
                "type": "array",
                "description": "Before/after pairs: the same subject from a similar angle, first in its 'before' state, then 'after'.",
                "items": {"type": "object", "properties": {
                    "before": {"type": "string"}, "after": {"type": "string"},
                    "subject": {"type": "string", "description": "What the pair shows, e.g. 'rear wheel'."}},
                    "required": ["before", "after", "subject"]},
            },
            "missing": {"type": "string", "description": "Anything the brief asks for that you could not find. Empty if nothing."},
        },
        "required": ["picks", "pairs"],
    },
}

SYSTEM = """You are an assistant editor culling a photo and video shoot before the edit. You see contact sheets of shots, each labelled with an ID (yellow labels are ~3 s video moments), plus a manifest. The user describes what material the edit needs.

Pick the shots that best serve the brief:
- First, every shot that matches something the brief asks for, even if it is a bit less sharp than others.
- Then fill up to the limits with the strongest supporting shots (variety of angles, action, details, the final result), so the editor has room to choose.
- Skip near-identical shots unless the brief needs both.
- Tag every pick with what it shows, in a few words, in the language of the brief.
- For before/after: look for the same subject (e.g. the same wheel, the same door) from a similar angle, once dirty/unfinished and once clean/finished. The manifest's "min" column is minutes since the shoot started, which helps tell before from after. Always add both shots of a pair to picks, with tags that say which state they show (e.g. 'roue avant, sale' / 'roue avant, propre').
Call submit_cull_selection once."""


LABEL_SYSTEM = """You are an assistant editor preparing a shoot the user has ALREADY culled by hand: every shot stays. You see contact sheets of the shots, each labelled with an ID (yellow labels are ~3 s video moments), plus a manifest in shooting order.

- Tag EVERY shot with what it shows, in 2-6 words, in the language of the user's note (French if there is no note). Put every shot in picks, in shooting order.
- Find before/after pairs: the same subject (the same wheel, the same seat, the same person's physique) from a similar angle, once in its before state and once after. The manifest's "min" column is minutes since the shoot started, which helps tell before from after. Tags of a pair should say which state they show.
Call submit_cull_selection once."""


def label_all(project: dict, note: str, progress) -> dict:
    """For a shoot the user culled by hand: tag every shot and find before/after pairs, keep everything."""
    cfg = config.load_config()
    items = project["items"]
    look = sorted([i for i in items if not i.get("speech")], key=lambda x: x["time"])[:MAX_LOOK]
    if not cfg.get("api_key") or not look:
        return project
    progress(f"Showing {len(look)} shots to Claude", 0.1)
    thumbs = config.project_dir(project["folder"]) / "thumbs"
    content: list[dict] = []
    for n, sheet in enumerate(planner.build_contact_sheets(look, thumbs, cols=6, rows=5, tile=200)):
        content.append({"type": "text", "text": f"Contact sheet {n + 1}:"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                    "data": base64.b64encode(sheet).decode("ascii")}})
    content.append({"type": "text", "text": (
        (f"NOTE FROM THE USER about this footage:\n{note.strip()}\n\n" if note.strip() else "")
        + f"MANIFEST, in shooting order:\n{planner.manifest(look)}")})
    progress("Claude is labelling your shots and finding before/after pairs", 0.3)
    res = planner.call_claude(cfg["api_key"], cfg.get("model") or config.MODELS[0], content, tool=TOOL,
                              system=LABEL_SYSTEM)
    by_id = {i["id"]: i for i in items}
    for p in res.get("picks", []):
        if p.get("id") in by_id and str(p.get("tag") or "").strip():
            by_id[p["id"]]["tag"] = str(p["tag"]).strip()[:60]
    project["pairs"] = [p for p in res.get("pairs", []) if p.get("before") in by_id and p.get("after") in by_id]
    if note.strip():
        project["cull_prompt"] = note.strip()
    progress("Labelling done", 1.0)
    return project


def guided_select(project: dict, brief: str, max_photos: int, max_segments: int, progress) -> dict:
    cfg = config.load_config()
    if not cfg.get("api_key"):
        raise ValueError("Guided culling needs a Claude API key. Add one in Settings, or clear the "
                         "\"What should the cull look for\" box.")
    items = project["items"]
    usable = [i for i in items if i.get("reason") not in HARD_REJECT]
    # one shot per burst: the burst's best photo already has no "similar to" reason
    look = [i for i in usable if not str(i.get("reason", "")).startswith("similar to")]
    if len(look) > MAX_LOOK:
        keep_ids = {i["id"] for i in sorted(look, key=lambda x: -x["score"])[:MAX_LOOK]}
        look = [i for i in look if i["id"] in keep_ids]
    look.sort(key=lambda x: x["time"])
    if not look:
        raise ValueError("No usable shots to choose from.")

    progress(f"Showing {len(look)} shots to Claude", 0.1)
    thumbs = config.project_dir(project["folder"]) / "thumbs"
    content: list[dict] = []
    sheets = planner.build_contact_sheets(look, thumbs, cols=6, rows=5, tile=200)
    for n, sheet in enumerate(sheets):
        content.append({"type": "text", "text": f"Contact sheet {n + 1}:"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                    "data": base64.b64encode(sheet).decode("ascii")}})
    n_photo = sum(1 for i in look if i["kind"] == "photo")
    content.append({"type": "text", "text": (
        f"WHAT THE EDIT NEEDS (from the user):\n{brief.strip()}\n\n"
        f"LIMITS: keep at most {max_photos} photos and {max_segments} video moments "
        f"(there are {n_photo} photos and {len(look) - n_photo} video moments to choose from).\n\n"
        f"MANIFEST, in shooting order:\n{planner.manifest(look)}")})

    progress("Claude is choosing shots for your brief", 0.3)
    res = planner.call_claude(cfg["api_key"], cfg.get("model") or config.MODELS[0], content, tool=TOOL, system=SYSTEM)

    by_id = {i["id"]: i for i in items}
    picks = [p for p in res.get("picks", []) if p.get("id") in by_id]
    pairs = [p for p in res.get("pairs", []) if p.get("before") in by_id and p.get("after") in by_id]
    tags = {p["id"]: str(p.get("tag", "")).strip()[:60] for p in picks}
    chosen: dict[str, str] = {}
    counts = {"photo": 0, "video": 0}
    limit = {"photo": max_photos, "video": max_segments}
    for p in pairs:   # pairs always make it in
        for k in ("before", "after"):
            it = by_id[p[k]]
            if p[k] not in chosen:
                chosen[p[k]] = tags.get(p[k]) or f"{p['subject']} ({k})"
                counts[it["kind"]] += 1
    for p in picks:
        it = by_id[p["id"]]
        if p["id"] in chosen or counts[it["kind"]] >= limit[it["kind"]]:
            continue
        chosen[p["id"]] = p["tag"].strip()[:60]
        counts[it["kind"]] += 1

    for it in items:
        if it["id"] in chosen:
            it["keep"] = True
            it["tag"] = chosen[it["id"]]
            it["reason"] = ""
        else:
            it.pop("tag", None)
            if it.get("keep") or not it.get("reason"):
                it["reason"] = "not needed for the brief"
            it["keep"] = False
    project["cull_prompt"] = brief.strip()
    project["pairs"] = pairs
    project["cull_missing"] = (res.get("missing") or "").strip()
    project["stats"]["photos_kept"] = counts["photo"]
    project["stats"]["segments_kept"] = counts["video"]
    progress("Guided cull done", 1.0)
    return project
