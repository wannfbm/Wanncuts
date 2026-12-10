"""Projects and versions.

Every result (an edit, a finished video, a subtitled video) is one version of a named
project, saved in <folder>/WannCuts_output/<name>v<N>/ together with
wanncuts_version.json, which holds everything needed to show it again and keep modifying it.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import config

STATE_FILE = "wanncuts_version.json"
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def safe_name(name: str, fallback: str = "project") -> str:
    n = _BAD.sub("", str(name or "")).strip().strip(".")
    n = re.sub(r"\s+", " ", n)[:60].strip()
    if not n:
        n = _BAD.sub("", str(fallback or "project")).strip().strip(".")[:60] or "project"
    return n


def _vre(name: str) -> re.Pattern:
    return re.compile(rf"^{re.escape(name)}(?:_v|v)(\d+)$", re.IGNORECASE)


def output_root(base: str | Path) -> Path:
    root = Path(base) / config.OUTPUT_DIRNAME
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".wanncuts_write_test"
        probe.touch()
        probe.unlink()
    except OSError:  # read-only card, etc.
        root = config.WORK_DIR / "output"
        root.mkdir(parents=True, exist_ok=True)
    return root


def new_version_dir(base: str | Path, name: str) -> tuple[int, Path]:
    root = output_root(base)
    rx = _vre(name)
    taken = [int(m.group(1)) for d in root.iterdir() if d.is_dir() and (m := rx.match(d.name))]
    n = max(taken, default=0) + 1
    d = root / vname(name, n)
    d.mkdir(parents=True, exist_ok=True)
    return n, d


def vname(name: str, n: int) -> str:
    return f"{name}_V{n}"


def save(state: dict) -> None:
    Path(state["out_dir"], STATE_FILE).write_text(json.dumps(state, indent=1, default=str), encoding="utf-8")


def _read(p: Path) -> dict | None:
    try:
        s = json.loads(p.read_text(encoding="utf-8"))
        return s if isinstance(s, dict) and s.get("kind") and s.get("name") else None
    except Exception:
        return None


def legacy_state(d: Path, name: str) -> dict | None:
    """An edit folder from the first WannCuts version (named by date, with plan.json but no project file)."""
    try:
        plan = json.loads((d / "plan.json").read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(plan, dict) or not plan.get("shots"):
        return None
    video = next((d / f for f in ("edit.mp4", "edit_no_music.mp4") if (d / f).exists()), None)
    # the footage folder is the one that holds WannCuts_output
    folder = d.parent.parent if d.parent.name.lower() == config.OUTPUT_DIRNAME.lower() else d.parent
    try:
        from . import cull
        project = cull.load_project(str(folder))
        starts = {i["id"]: i.get("start", 0.0) for i in project["items"]} if project else {}
    except Exception:
        starts = {}
    shots = []
    for s in plan["shots"]:
        r = {k: s.get(k) for k in ("id", "duration", "speed", "ramp", "motion", "transition", "effect", "text",
                                   "text_position", "color") if s.get(k) not in (None, "")}
        if s.get("kind") == "video" and s["id"] in starts and s.get("src_in") is not None:
            r["start_offset"] = round(max(0.0, float(s["src_in"]) - float(starts[s["id"]])), 3)
        if isinstance(s.get("after"), dict) and s["after"].get("id"):
            r["before_after_with"] = s["after"]["id"]
        shots.append(r)
    raw = {k: plan.get(k) for k in ("title", "look", "vignette", "grain", "notes", "before_after_labels")}
    raw["shots"] = shots
    length = str(int(round(float(plan.get("duration") or 30))))
    return {"kind": "edit", "name": name, "n": 0, "legacy": d.name, "base": str(folder), "folder": str(folder),
            "prompt": "Edit from an earlier WannCuts version: " + str(plan.get("title") or ""),
            "settings": {"aspect": plan.get("aspect") if plan.get("aspect") in config.ASPECTS else "9:16",
                         "length": length, "music_start": 0.0, "clip_sound": "off", "framing": "crop"},
            "ref_src": "", "music": "", "raw": raw, "plan": plan, "reference": None, "bpm": None,
            "video": str(video) if video else "", "out_dir": str(d),
            "fcpxml": str(d / "timeline_for_resolve.fcpxml")}


def open_path(path: str, name_hint: str = "") -> tuple[list[dict], int]:
    """Load every version of the project that `path` points at.

    `path` may be one version folder (…/julienrs6v2), a WannCuts_output folder, or the
    footage folder that contains WannCuts_output. Returns (versions sorted by number, index to show).
    """
    p = Path(str(path).strip().strip('"'))
    if p.is_file():
        p = p.parent
    if not p.is_dir():
        raise ValueError("That folder does not exist.")
    picked = _read(p / STATE_FILE)
    legacy_name = safe_name(name_hint, "old edits")
    if not picked and (p / "plan.json").exists():
        picked = legacy_state(p, legacy_name)
    if picked:
        root = p.parent
    elif (p / config.OUTPUT_DIRNAME).is_dir():
        root = p / config.OUTPUT_DIRNAME
    else:
        root = p
    found = []
    for d in root.iterdir() if root.is_dir() else []:
        s = _read(d / STATE_FILE) if d.is_dir() else None
        if not s and d.is_dir() and (d / "plan.json").exists():
            s = legacy_state(d, picked["name"] if picked else legacy_name)
        if s:
            s["out_dir"] = str(d)  # the folder may have been moved
            found.append(s)
    if not found:
        raise ValueError("No WannCuts project found there. Pick a WannCuts_output folder or one of the "
                         "folders inside it (for example julienrs6_V2).")
    if picked:
        name = picked["name"]
    else:  # the most recently changed project in that folder
        def mtime(s: dict) -> float:
            for f in (STATE_FILE, "plan.json"):
                q = Path(s["out_dir"], f)
                if q.exists():
                    return q.stat().st_mtime
            return 0.0
        name = max(found, key=mtime)["name"]
    versions = sorted((s for s in found if s["name"].lower() == name.lower()),
                      key=lambda s: (s["n"], s.get("legacy") or ""))
    idx = len(versions) - 1
    if picked:
        idx = next((k for k, s in enumerate(versions)
                    if s["n"] == picked["n"] and s.get("legacy") == picked.get("legacy")), idx)
    return versions, idx
