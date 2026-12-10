"""Style presets: remember how an edit you liked was cut, and ask for the same style next time.

Stored on this PC only, in <WannCuts>/presets/styles.json (not uploaded to GitHub).
"""
from __future__ import annotations

import json
from collections import Counter

from . import config

DIR = config.APP_DIR / "presets"


def _file():
    DIR.mkdir(exist_ok=True)
    return DIR / "styles.json"


def list_styles() -> list[dict]:
    try:
        d = json.loads(_file().read_text(encoding="utf-8"))
        return d if isinstance(d, list) else []
    except Exception:
        return []


def get(name: str | None) -> dict | None:
    if not name:
        return None
    return next((s for s in list_styles() if s["name"].lower() == str(name).lower()), None)


def from_plan(name: str, plan: dict, settings: dict, note: str = "") -> dict:
    shots = plan.get("shots") or []
    lens = sorted(s["duration"] for s in shots) or [1.0]
    med = lens[len(lens) // 2]
    tr = Counter(s.get("transition", "cut") for s in shots)
    fx = Counter(s.get("effect", "none") for s in shots if s.get("effect", "none") != "none")
    mo = Counter(s.get("motion", "none") for s in shots if s.get("motion", "none") != "none")
    n = max(1, len(shots))
    return {"name": name.strip()[:60], "note": note.strip()[:300],
            "look": plan.get("look", "natural"), "intensity": plan.get("intensity", "medium"),
            "vignette": bool(plan.get("vignette")), "grain": bool(plan.get("grain")),
            "median_shot": round(med, 2), "shortest": round(lens[0], 2), "longest": round(lens[-1], 2),
            "transitions": {k: round(v / n, 2) for k, v in tr.most_common()},
            "effects": {k: round(v / n, 2) for k, v in fx.most_common()},
            "motions": {k: round(v / n, 2) for k, v in mo.most_common(4)},
            "text_share": round(sum(1 for s in shots if s.get("text")) / n, 2),
            "aspect": settings.get("aspect", "9:16"), "length": settings.get("length", "auto")}


def save(style: dict) -> list[dict]:
    if not style.get("name"):
        raise ValueError("Give the style a name.")
    items = [s for s in list_styles() if s["name"].lower() != style["name"].lower()] + [style]
    items.sort(key=lambda s: s["name"].lower())
    _file().write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")
    return items


def delete(name: str) -> list[dict]:
    items = [s for s in list_styles() if s["name"].lower() != name.lower()]
    _file().write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")
    return items


def brief(style: dict) -> str:
    pct = lambda d: ", ".join(f"{k.replace('_', ' ')} {int(v * 100)}%" for k, v in d.items()) or "none"  # noqa: E731
    return (f"STYLE PRESET \"{style['name']}\" (an edit the user liked; match this style unless the prompt says otherwise): "
            f"look {style['look']}, effects intensity {style['intensity']}, vignette {'on' if style['vignette'] else 'off'}, "
            f"grain {'on' if style['grain'] else 'off'}; shot length median {style['median_shot']} s "
            f"(from {style['shortest']} to {style['longest']} s); transitions: {pct(style['transitions'])}; "
            f"effects on shots: {pct(style['effects'])}; camera moves: {pct(style['motions'])}; "
            f"on-screen text on {int(style['text_share'] * 100)}% of shots."
            + (f" User's note about this style: {style['note']}" if style.get("note") else ""))
