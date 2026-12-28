"""WannCuts - local app. Run with run.bat (Windows) or `python app.py`."""
from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import traceback
import webbrowser
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file

from wanncuts import brand, config, cull, finish, guide, planner, render, session, styles, subtitles, template
from wanncuts.render import LOUD

PORT = int(os.environ.get("WANNCUTS_PORT", "8765"))
TOKEN = secrets.token_urlsafe(18)
app = Flask(__name__, static_folder=None)

JOB = {"running": False, "kind": "", "message": "", "progress": 0.0, "error": "", "done": False, "result": None}
MEDIA_OK: set[str] = set()
_job_lock = threading.Lock()


def _progress(msg: str, frac: float) -> None:
    JOB["message"] = msg
    JOB["progress"] = round(float(max(0.0, min(1.0, frac))), 4)


def start_job(kind: str, fn) -> bool:
    with _job_lock:
        if JOB["running"]:
            return False
        JOB.update(running=True, kind=kind, message="Starting", progress=0.0, error="", done=False, result=None)

    def run():
        try:
            planner.USAGE.clear()
            JOB["result"] = fn()
        except Exception as e:  # shown to the user
            traceback.print_exc()
            JOB["error"] = str(e) or e.__class__.__name__
        finally:
            JOB["running"] = False
            JOB["done"] = True

    threading.Thread(target=run, daemon=True).start()
    return True


@app.before_request
def guard():
    if request.path.startswith("/api/") and request.headers.get("X-WannCuts-Token") != TOKEN:
        abort(403)


@app.get("/")
def index():
    html = (config.APP_DIR / "static" / "index.html").read_text(encoding="utf-8")
    return html.replace("__TOKEN__", TOKEN)


def _public_config() -> dict:
    cfg = config.load_config()
    key = cfg.get("api_key", "")
    return {"has_key": bool(key), "key_hint": ("…" + key[-4:]) if len(key) > 8 else "",
            "model": cfg.get("model"), "models": config.MODELS, "max_photos": cfg.get("max_photos"),
            "max_segments": cfg.get("max_segments"), "aspects": list(config.ASPECTS.keys()),
            "last_folder": cfg.get("last_folder", ""), "spent_usd": float(cfg.get("spent_usd") or 0),
            "encoder": cfg.get("encoder", "auto"),
            "review_site": cfg.get("review_site", ""), "review_key": cfg.get("review_key", "")}


@app.get("/api/state")
def state():
    return jsonify(_public_config())


@app.post("/api/config")
def set_config():
    data = request.get_json(force=True) or {}
    upd = {}
    if "api_key" in data:
        upd["api_key"] = str(data["api_key"]).strip()
    if data.get("model") in config.MODELS:
        upd["model"] = data["model"]
    if data.get("encoder") in ("auto", "cpu"):
        upd["encoder"] = data["encoder"]
    if "review_site" in data:
        upd["review_site"] = str(data["review_site"]).strip().rstrip("/")[:200]
    if "review_key" in data:
        upd["review_key"] = str(data["review_key"]).strip()[:200]
    for k in ("max_photos", "max_segments"):
        if k in data:
            try:
                upd[k] = int(max(5, min(150, int(data[k]))))
            except Exception:
                pass
    config.save_config(upd)
    return jsonify(_public_config())


_DIALOG = r"""
import sys, tkinter as tk
from tkinter import filedialog
root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True)
kind = sys.argv[1]
if kind == 'folder':
    p = filedialog.askdirectory(title='Choose the folder with your photos and videos')
elif kind == 'image':
    p = filedialog.askopenfilename(title='Choose the logo (a PNG with a transparent background looks best)', filetypes=[('Images', '*.png *.jpg *.jpeg *.webp *.svg'), ('All files', '*.*')])
elif kind == 'photo':
    p = filedialog.askopenfilename(title='Choose a photo', filetypes=[('Photos and RAW', '*.arw *.srf *.sr2 *.nef *.nrw *.cr2 *.cr3 *.dng *.orf *.rw2 *.pef *.raf *.rwl *.srw *.3fr *.iiq *.jpg *.jpeg *.png *.webp *.heic *.heif *.tif *.tiff *.bmp'), ('All files', '*.*')])
elif kind == 'subs':
    p = filedialog.askopenfilename(title='Choose the saved subtitles file', filetypes=[('Saved subtitles', '*.json'), ('All files', '*.*')])
elif kind == 'video':
    p = filedialog.askopenfilename(title='Choose a video', filetypes=[('Video', '*.mp4 *.mov *.m4v *.mkv *.webm *.avi'), ('All files', '*.*')])
else:
    p = filedialog.askopenfilename(title='Choose a music file', filetypes=[('Audio', '*.mp3 *.wav *.m4a *.aac *.flac *.ogg'), ('All files', '*.*')])
sys.stdout.buffer.write((p or '').encode('utf-8'))
"""


@app.post("/api/browse")
def browse():
    kind = (request.get_json(force=True) or {}).get("kind", "folder")
    if kind not in ("folder", "video", "audio", "image", "photo", "subs"):
        abort(400)
    try:
        p = subprocess.run([sys.executable, "-c", _DIALOG, kind], capture_output=True, timeout=600)
        path = p.stdout.decode("utf-8", errors="replace").strip()
    except Exception:
        path = ""
    if path and sys.platform == "win32":
        path = path.replace("/", "\\")
    return jsonify({"path": path})


def _slim(project: dict) -> dict:
    keys = ("id", "kind", "name", "thumb", "keep", "reason", "score", "minute", "start", "end", "tag", "speech", "text")
    return {"folder": project["folder"], "stats": project["stats"],
            "cull_prompt": project.get("cull_prompt", ""), "pairs": project.get("pairs", []),
            "cull_missing": project.get("cull_missing", ""),
            "items": [{k: i.get(k) for k in keys if k in i} for i in project["items"]]}


@app.post("/api/cull")
def api_cull():
    data = request.get_json(force=True) or {}
    folder = str(data.get("folder", "")).strip().strip('"')
    brief = str(data.get("cull_prompt", "")).strip()
    listen = bool(data.get("speech"))
    keep_all = bool(data.get("keep_all"))
    slang = str(data.get("speech_lang") or "fr")
    if not folder or not Path(folder).is_dir():
        return jsonify({"error": "That folder does not exist."}), 400
    cfg = config.load_config()
    if brief and not keep_all and not cfg.get("api_key"):
        return jsonify({"error": "Guided culling needs a Claude API key. Add one in Settings, or clear the "
                                 "\"What should the cull look for\" box."}), 400

    def work():
        mp, ms = int(cfg["max_photos"]), int(cfg["max_segments"])
        scale = (0.5 if listen else 0.75) if brief else (0.6 if listen else 1.0)
        if keep_all:   # already culled by hand: keep every file, just sort, tag and pair
            label = bool(cfg.get("api_key"))
            scale = (0.4 if listen else 0.6) if label else (0.6 if listen else 1.0)
            project = cull.cull_folder(folder, mp, ms, lambda m, f: _progress(m, f * scale), keep_all=True)
            if label:
                end = 0.6 if listen else 1.0
                project = guide.label_all(project, brief, lambda m, f: _progress(m, scale + (end - scale) * f))
                cull.save_project(project)
        else:
            project = cull.cull_folder(folder, mp, ms, lambda m, f: _progress(m, f * scale))
        if brief and not keep_all:
            project = guide.guided_select(project, brief, mp, ms,
                                          lambda m, f: _progress(m, scale + (0.6 - scale if listen else 1 - scale) * f))
            cull.save_project(project)
        if listen:
            from wanncuts import speech
            _progress("Loading the speech model (first use downloads it)", 0.6)
            project = speech.add_speech_items(project, slang, lambda m, f: _progress(m, 0.6 + 0.4 * f))
            cull.save_project(project)
        config.save_config({"last_folder": folder})
        return {"folder": folder}

    if not start_job("cull", work):
        return jsonify({"error": "Another task is still running."}), 409
    return jsonify({"ok": True})


@app.post("/api/reset")
def api_reset():
    if JOB.get("running"):
        return jsonify({"error": "Wait for the current task to finish first."}), 409
    folder = str((request.get_json(force=True) or {}).get("folder", "")).strip().strip('"')
    if folder:
        d = config.project_dir(folder)
        if d.exists() and config.WORK_DIR.resolve() in d.resolve().parents:
            shutil.rmtree(d, ignore_errors=True)
    SESSION["versions"].clear(); SESSION["cur"] = -1
    config.save_config({"last_folder": ""})
    return jsonify({"ok": True})


@app.get("/api/job")
def api_job():
    return jsonify(JOB)


@app.get("/api/project")
def api_project():
    folder = request.args.get("folder", "")
    project = cull.load_project(folder) if folder and Path(folder).is_dir() else None
    if not project:
        return jsonify({"error": "No analysis for that folder yet."}), 404
    return jsonify(_slim(project))


@app.post("/api/keep")
def api_keep():
    data = request.get_json(force=True) or {}
    project = cull.load_project(data.get("folder", ""))
    if not project:
        abort(404)
    for it in project["items"]:
        if it["id"] == data.get("id"):
            it["keep"] = bool(data.get("keep"))
            if it["keep"]:
                it["reason"] = ""
            elif not it.get("reason"):
                it["reason"] = "removed by you"
    cull.save_project(project)
    return jsonify({"ok": True})


@app.get("/thumb")
def thumb():
    folder, name = request.args.get("folder", ""), os.path.basename(request.args.get("name", ""))
    f = config.project_dir(folder) / "thumbs" / name
    if not f.exists():
        abort(404)
    return send_file(f, max_age=3600)


SESSION: dict = {"versions": [], "cur": -1}
REF_CACHE: dict = {}
KIND_LABEL = {"edit": "Edit", "finish": "Finished video", "subs": "Subtitles"}


def _cur() -> dict | None:
    v, c = SESSION["versions"], SESSION["cur"]
    return v[c] if 0 <= c < len(v) else None


def _base_for_video(video: str) -> str:
    """Folder that gets WannCuts_output: the video's folder, or the footage folder when the
    video is itself a WannCuts version (…/WannCuts_output/namev2/namev2.mp4)."""
    p = Path(video).resolve().parent
    if p.parent.name.lower() == config.OUTPUT_DIRNAME.lower():
        return str(p.parent.parent)
    return str(p)


def _same(a: str, b: str) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return a == b


def _add_version(state: dict) -> dict:
    costs = [u["cost"] for u in planner.USAGE if u.get("cost") is not None]
    if planner.USAGE:
        state["claude_cost"] = round(sum(costs), 4) if costs else None
        state["claude_tokens"] = [sum(u["in"] for u in planner.USAGE), sum(u["out"] for u in planner.USAGE)]
    vs = SESSION["versions"]
    if vs and (vs[0]["name"].lower() != state["name"].lower() or not _same(vs[0]["base"], state["base"])):
        vs.clear()
    vs.append(state)
    SESSION["cur"] = len(vs) - 1
    session.save(state)
    if state["kind"] == "subs" and state.get("words"):
        from wanncuts import subsfile
        subsfile.save(Path(state["out_dir"], session.vname(state["name"], state["n"]) + subsfile.SUFFIX),
                      state["cues"], state["words"], state["style"], state["language"])
    _allow_media(state)
    return _view()


def _allow_media(state: dict) -> None:
    for k in ("video", "source", "cover"):
        if state.get(k) and Path(state[k]).exists():
            MEDIA_OK.add(str(Path(state[k]).resolve()))


def _plan_view(plan: dict) -> dict:
    return {"title": plan["title"], "look": plan["look"], "notes": plan["notes"], "planner": plan["planner"],
            "duration": plan["duration"], "warnings": plan["warnings"], "aspect": plan["aspect"],
            "shots": [{"n": k + 1, "id": s["id"] + (" → " + s["after"]["id"] if "after" in s else ""),
                       "kind": "before/after" if "after" in s else s["kind"], "thumb": s.get("thumb"),
                       "t": s["timeline_in"], "duration": round(s["duration"], 2),
                       "speed": s.get("speed", 1.0), "ramp": s.get("ramp", "none"), "motion": s.get("motion"),
                       "transition": s.get("transition"), "effect": s.get("effect"), "text": s.get("text", ""),
                       "color": planner.color_text(s.get("color"))}
                      for k, s in enumerate(plan["shots"])]}


def _vtitle(st: dict) -> str:
    if st.get("legacy"):
        return f"old edit {st['legacy']}"
    return session.vname(st["name"], st["n"])


def _view() -> dict:
    st = _cur()
    if not st:
        return {"empty": True}
    v = {"n": st["n"], "name": st["name"], "kind": st["kind"], "label": KIND_LABEL[st["kind"]],
         "video": st.get("video", ""), "out_dir": st["out_dir"], "cur": SESSION["cur"],
         "vtitle": _vtitle(st), "history": st.get("history") or [],
         "extras": [Path(x).name for x in (st.get("extras") or []) if Path(x).exists()],
         "brand": (st.get("settings") or {}).get("brand", ""),
         "cover": st.get("cover") if st.get("cover") and Path(st["cover"]).exists() else "",
         "caption": st.get("caption", ""), "hashtags": st.get("hashtags") or [],
         "claude_cost": st.get("claude_cost"), "claude_tokens": st.get("claude_tokens"),
         "versions": [{"n": x["n"], "kind": x["kind"], "label": KIND_LABEL[x["kind"]], "title": _vtitle(x)}
                      for x in SESSION["versions"]]}
    if st["kind"] == "edit":
        v.update(plan=_plan_view(st["plan"]), folder=st["folder"], bpm=st.get("bpm"),
                 reference={k: st["reference"][k] for k in ("duration", "shots", "median_shot")}
                 if st.get("reference") else None)
    elif st["kind"] == "finish":
        plan, an = st["plan"], st["an"]
        v.update(notes=plan["notes"], planner=plan["planner"], look=plan["look"], duration=an["duration"],
                 shots=len(an["shots"]), size=st.get("size"), source=st["source"],
                 extras=[x for x, on in (("vignette", plan["vignette"]), ("grain", plan["grain"]),
                                         ("original sound muted", plan["original_sound"] == "mute"),
                                         ("music", bool(st.get("music")))) if on],
                 touches=[{"shot": s["shot"], "t": round(s["start"], 2), "flash": s["flash"], "effect": s["effect"],
                           "transition": s.get("transition", "cut"), "strength": s.get("strength") or "",
                           "motion": s["motion"], "text": s["text"], "color": planner.color_text(s.get("color"))}
                          for s in plan["shots"]])
    else:
        v.update(cues=st["cues"], style=st["style"], language=st.get("language", "fr"), srt=st.get("srt", ""),
                 note=st.get("note", ""), source=st["source"], crop=st.get("crop"),
                 source_ok=Path(st["source"]).exists())
    return v


def _post_extras(plan: dict, video: str, out: Path, stem: str, duration: float) -> dict:
    """Cover image and caption file next to the video."""
    from wanncuts import social
    cov = plan.get("cover") or {}
    title = cov.get("title") or ""
    try:
        cp = social.make_cover(video, cov.get("at"), title, out / f"{stem}_cover.jpg", duration)
    except Exception as e:
        print("cover:", e)
        cp = None
    social.write_caption(plan, out / f"{stem}_caption.txt")
    if cp:
        MEDIA_OK.add(str(Path(cp).resolve()))
    return {"cover": str(cp) if cp else "", "caption": plan.get("caption", ""), "hashtags": plan.get("hashtags", [])}


def _rename(src: Path, dst: Path) -> Path:
    try:
        if dst.exists():
            dst.unlink()
        src.rename(dst)
        return dst
    except OSError:
        return src


def _run_edit(name: str, folder: str, prompt: str, settings: dict, ref_src: str, music: str,
              previous: dict | None, feedback: str, reference: dict | None = None,
              history: list[str] | None = None, used_pairs: list | None = None,
              manual_raw: dict | None = None) -> dict:
    project = cull.load_project(folder)
    if not project:
        if not Path(folder).is_dir():
            raise ValueError("The footage folder of this project was not found: " + folder)
        cfg = config.load_config()
        project = cull.cull_folder(folder, int(cfg["max_photos"]), int(cfg["max_segments"]),
                                   lambda m, f: _progress(m, 0.2 * f))
    pdir = config.project_dir(folder)
    reference = reference or (REF_CACHE.get(ref_src) if ref_src else None)
    if ref_src and reference is None:
        _progress("Studying the reference video", 0.02)
        if ref_src.lower().startswith(("http://", "https://")):
            ref_path = template.download_reference(ref_src, pdir / "reference")
        else:
            ref_path = Path(ref_src.strip('"'))
            if not ref_path.exists():
                raise ValueError("The reference video file was not found.")
        reference = template.analyze_reference(ref_path, pdir / "reference" / "frames")
    if ref_src and reference:
        REF_CACHE[ref_src] = reference
    beats = None
    if music:
        if not Path(music).exists():
            raise ValueError("The music file was not found.")
        _progress("Finding the beat", 0.08)
        beats = template.detect_beats(music)
    if not manual_raw:
        _progress("Planning the edit" + (" with Claude" if config.load_config().get("api_key") else ""), 0.12)
    history = list(history or [])
    used_pairs = [list(p) for p in (used_pairs or [])]
    for s in (previous or {}).get("shots", []):   # the pair(s) in the plan being revised
        p = [s.get("id"), s.get("before_after_with")]
        if p[1] and p not in used_pairs:
            used_pairs.append(p)
    if manual_raw:
        raw = manual_raw
        raw["planner"] = "your manual changes"
        note = "Manual changes made by hand in the shot editor (shots, order, lengths, effects): keep them."
        if not history or history[-1] != note:
            history.append(note)
    else:
        raw = planner.make_plan(project, prompt, settings, reference, beats, previous=previous, feedback=feedback,
                                history=history, used_pairs=used_pairs)
        if feedback.strip():
            history.append(feedback.strip())
    plan = planner.normalize_plan(raw, project, settings, beats)
    n, out = session.new_version_dir(folder, name)
    res = render.render_plan(plan, project, out, settings, music or None,
                             lambda m, f: _progress(m, 0.25 + 0.75 * f))
    stem = session.vname(name, n)
    final = Path(res["video"])
    if final.name == "edit.mp4":
        _rename(out / "edit_no_music.mp4", out / f"{stem}_no_music.mp4")
    final = _rename(final, out / f"{stem}.mp4")
    post = _post_extras(plan, str(final), out, stem, plan.get("total_duration") or plan["duration"])
    extras = []
    for k, asp in enumerate(settings.get("extra_formats") or []):
        _progress(f"Rendering the {asp} version", 0.9)
        s2 = dict(settings, aspect=asp)
        p2 = planner.normalize_plan(raw, project, s2, beats)
        sub = out / ("format_" + asp.replace(":", "x"))
        r2 = render.render_plan(p2, project, sub, s2, music or None, lambda m, f: _progress(f"{asp}: {m}", 0.9))
        extras.append(str(_rename(Path(r2["video"]), out / f"{stem}_{asp.replace(':', 'x')}.mp4")))
    return _add_version({"kind": "edit", "name": name, "n": n, "base": folder, "folder": folder,
                         "prompt": prompt, "settings": settings, "ref_src": ref_src, "music": music,
                         "raw": raw, "plan": plan, "reference": reference, "bpm": beats["bpm"] if beats else None,
                         "video": str(final), "out_dir": str(out), "fcpxml": res["fcpxml"], "history": history,
                         "extras": extras, **post,
                         "used_pairs": used_pairs})


def _run_finish(name: str, video: str, prompt: str, settings: dict, music: str,
                previous: dict | None, feedback: str, an: dict | None = None,
                history: list[str] | None = None) -> dict:
    if not Path(video).is_file():
        raise ValueError("The video of this project was not found: " + video)
    if not an or not Path(an.get("work", "")).is_dir() or an.get("video") != video:
        an = finish.analyze(video, _progress)
    bpm = None
    if music:
        if not Path(music).exists():
            raise ValueError("The music file was not found.")
        _progress("Finding the beat", 0.2)
        beats = template.detect_beats(music)
        bpm = beats["bpm"] if beats else None
    _progress("Planning the finishing touches" + (" with Claude" if config.load_config().get("api_key") else ""), 0.22)
    history = list(history or [])
    raw = finish.make_plan(an, prompt, settings, bpm, previous=previous, feedback=feedback, history=history)
    if feedback.strip():
        history.append(feedback.strip())
    plan = finish.normalize(raw, an)
    base = _base_for_video(video)
    n, out = session.new_version_dir(base, name)
    res = finish.render(an, plan, settings, music or None, _progress, out_dir=out, out_name=session.vname(name, n))
    post = _post_extras(plan, res["video"], Path(res["out_dir"]), session.vname(name, n),
                        float(config.probe(res["video"]).get("duration") or an["duration"]))
    extras = []
    for asp in settings.get("extra_formats") or []:
        _progress(f"Rendering the {asp} version", 0.95)
        r2 = finish.render(an, plan, dict(settings, aspect=asp), music or None, lambda m, f: None,
                           out_dir=out, out_name=session.vname(name, n) + "_" + asp.replace(":", "x"))
        extras.append(r2["video"])
    return _add_version({"kind": "finish", "name": name, "n": n, "base": base, "source": video, "an": an,
                         "prompt": prompt, "settings": settings, "music": music, "raw": raw, "plan": plan,
                         "size": res["size"], "video": res["video"], "out_dir": res["out_dir"], "history": history,
                         "extras": extras, **post})


def _run_subs(name: str, video: str, language: str, style: str, quality: str, cues: list | None = None,
              words: list | None = None) -> dict:
    if not Path(video).is_file():
        raise ValueError("The video to subtitle was not found: " + video)
    if cues is None:
        tr = subtitles.transcribe(video, language, style, quality, lambda m, f: _progress(m, 0.7 * f))
        cues, words = tr["cues"], tr.get("words")
    base = _base_for_video(video)
    n, out = session.new_version_dir(base, name)
    res = subtitles.burn(video, cues, style, lambda m, f: _progress(m, 0.7 + 0.3 * f),
                         out_dir=out, out_name=session.vname(name, n))
    return _add_version({"kind": "subs", "name": name, "n": n, "base": base, "source": video,
                         "cues": cues, "words": words, "style": style, "language": language, "quality": quality,
                         "srt": res["srt"], "note": res.get("note", ""), "video": res["video"] or "",
                         "size": res.get("size"), "crop": res.get("crop"),
                         "out_dir": res["out_dir"]})


def _run_clean_subs(name: str, video: str, language: str, style: str, quality: str) -> dict:
    """"Finish a video" with only subtitles asked and "Clean up the audio" ticked: clean the sound
    first, on a copy, and subtitle that copy so later subtitle changes keep the clean sound."""
    src = Path(video)
    if not src.is_file() or not config.probe(src).get("has_audio"):
        return _run_subs(name, video, language, style, quality)
    ext = src.suffix if src.suffix.lower() in (".mp4", ".mov", ".m4v") else ".mkv"
    folder = session.output_root(_base_for_video(video)) / "_audio"
    folder.mkdir(exist_ok=True)
    n = 1
    while (out := folder / f"{src.stem}_audio{n}{ext}").exists():   # never overwrite one in use
        n += 1
    _progress("Cleaning up the sound", 0.01)
    # words are read from the original sound, the picture is copied untouched
    tr = subtitles.transcribe(video, language, style, quality, lambda m, f: _progress(m, 0.6 * f))
    _progress("Cleaning up the sound", 0.65)
    config.run_ffmpeg_checked(["-i", str(src.resolve()), "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy",
                               "-filter_complex_threads", "1", "-af", f"highpass=f=80,afftdn=nf=-50,{LOUD}",
                               "-c:a", "aac", "-b:a", "192k", str(out.resolve())],
                              what="Cleaning up the sound", timeout=3600)
    return _run_subs(name, str(out), language, style, quality, tr["cues"], tr.get("words"))


def _normalized_copy(video: str) -> str:
    """A copy with the volume at social-media loudness and nothing else done to the sound."""
    src = Path(video)
    if not src.is_file() or not config.probe(src).get("has_audio"):
        return video
    ext = src.suffix if src.suffix.lower() in (".mp4", ".mov", ".m4v") else ".mkv"
    folder = session.output_root(_base_for_video(video)) / "_audio"
    folder.mkdir(exist_ok=True)
    n = 1
    while (out := folder / f"{src.stem}_loud{n}{ext}").exists():
        n += 1
    _progress("Evening out the volume", 0.01)
    config.run_ffmpeg_checked(["-i", str(src.resolve()), "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy",
                               "-af", LOUD, "-c:a", "aac", "-b:a", "192k", str(out.resolve())],
                              what="Evening out the volume", timeout=3600)
    return str(out)


def _run_saved_subs(name: str, video: str, old: dict, quality: str) -> dict:
    """Saved lines on a new export: listen to it to find the words, then move the lines there."""
    from wanncuts import subsfile
    lang = old.get("language") or "fr"
    tr = subtitles.transcribe(video, lang, "tiktok", quality, lambda m, f: _progress(m, 0.7 * f))
    cues = subsfile.retime(old["cues"], old["words"], tr["words"])
    if not cues:
        raise ValueError("These saved subtitles don't match what is said in this video.")
    return _run_subs(name, video, lang, old.get("style") or "tiktok", quality, cues, tr["words"])


def _settings(data: dict) -> dict:
    aspect = data.get("aspect") if data.get("aspect") in config.ASPECTS else "9:16"
    length = str(data.get("length") or "auto")
    if length != "auto":
        try:
            length = str(int(max(5, min(180, float(length)))))
        except Exception:
            length = "auto"
    try:
        ms = max(0.0, float(data.get("music_start") or 0))
    except Exception:
        ms = 0.0
    return {"aspect": aspect, "length": length, "music_start": ms,
            "clip_sound": "keep" if data.get("clip_sound") == "keep" else "off",
            "audio_fix": "off" if data.get("audio_fix") == "off" else "on",
            "brand": str(data.get("brand") or "") if brand.get(data.get("brand")) else "",
            "extra_formats": [a for a in (data.get("extra_formats") or []) if a in config.ASPECTS and a != aspect][:3],
            "style": str(data.get("style") or "") if styles.get(data.get("style")) else "",
            "framing": "blur" if data.get("framing") == "blur" else "crop",
            "story_order": data.get("story_order") if data.get("story_order") in ("auto", "recorded", "script") else "auto",
            "script": str(data.get("script") or "")[:6000],
            "jump_zoom": data.get("jump_zoom") != "off"}


def _finish_settings(data: dict) -> dict:
    try:
        ms = max(0.0, float(data.get("music_start") or 0))
    except Exception:
        ms = 0.0
    return {"uhd": bool(data.get("uhd")),
            "aspect": data.get("aspect") if data.get("aspect") in config.ASPECTS else "keep",
            "framing": "blur" if data.get("framing") == "blur" else "crop", "music_start": ms,
            "audio_fix": "off" if data.get("audio_fix") == "off" else "on",
            "brand": str(data.get("brand") or "") if brand.get(data.get("brand")) else "",
            "extra_formats": [a for a in (data.get("extra_formats") or []) if a in config.ASPECTS
                              and a != data.get("aspect")][:3]}


def _busy():
    return jsonify({"error": "Another task is still running."}), 409


@app.post("/api/generate")
def api_generate():
    data = request.get_json(force=True) or {}
    folder = str(data.get("folder", "")).strip()
    prompt = str(data.get("prompt", "")).strip()
    if not prompt:
        return jsonify({"error": "Write a prompt first."}), 400
    name = session.safe_name(data.get("name"), Path(folder).name)
    settings = _settings(data)
    ref_src = str(data.get("reference") or "").strip()
    music = str(data.get("music") or "").strip().strip('"')
    try:
        nvar = max(1, min(3, int(data.get("variations") or 1)))
    except (TypeError, ValueError):
        nvar = 1
    if nvar > 1 and not config.load_config().get("api_key"):
        nvar = 1   # the built-in planner always makes the same edit

    def job():
        global _progress
        base_progress, res = _progress, None
        for k in range(nvar):
            s2 = dict(settings)
            if nvar > 1:
                s2["variation_note"] = (f"VARIATION {k + 1} OF {nvar}: the user asked for {nvar} different takes. "
                                        + ("Make this one your best interpretation of the prompt." if k == 0 else
                                           "Make this one clearly different from the other takes: a different opening "
                                           "shot, structure and pacing, and different transitions or look, while still "
                                           "following the prompt."))

                def scaled(m, f, k=k):
                    base_progress(f"Take {k + 1} of {nvar}: {m}", (k + f) / nvar)
                _progress = scaled
            try:
                res = _run_edit(name, folder, prompt, s2, ref_src, music, None, "")
            finally:
                _progress = base_progress
        return res

    if not start_job("edit", job):
        return _busy()
    return jsonify({"ok": True})


@app.post("/api/finish")
def api_finish():
    data = request.get_json(force=True) or {}
    video = str(data.get("video") or "").strip().strip('"')
    prompt = str(data.get("prompt") or "").strip()
    if not video or not Path(video).is_file():
        return jsonify({"error": "Choose the video to finish first."}), 400
    if not prompt:
        return jsonify({"error": "Write what the video needs."}), 400
    name = session.safe_name(data.get("name"), Path(video).stem)
    settings = _finish_settings(data)
    music = str(data.get("music") or "").strip().strip('"')
    subs = _sub_opts({"language": data.get("subs_language"), "style": data.get("subs_style")}) \
        if data.get("subs") else None

    def work():
        view = _run_finish(name, video, prompt, settings, music, None, "")
        return _finish_then_subtitle(view, *subs) if subs else view

    if not start_job("finish", work):
        return _busy()
    return jsonify({"ok": True})


def _finish_then_subtitle(view: dict, lang: str, style: str, quality: str) -> dict:
    """Subtitles on top of the video just finished, saved as the next version. If they can't be
    made (no speech, component missing), the finished video is still shown, with the reason."""
    st = _cur()
    try:
        return _run_subs(st["name"], st["video"], lang, style, quality)
    except Exception as e:
        traceback.print_exc()
        note = f"Subtitles were not added: {e}"
        st["plan"]["notes"] = f"{note}\n{st['plan'].get('notes') or ''}".strip()
        session.save(st)
        return dict(view, notes=st["plan"]["notes"])


def _earlier_subs(video: str) -> dict | None:
    """The newest subtitled version of this project whose video is as long as this one, so that
    after a color or sound change the lines don't have to be transcribed and corrected again."""
    length = _video_duration(video)
    for v in reversed(SESSION["versions"]):
        if v["kind"] == "subs" and v.get("cues") and v.get("video") and Path(v["video"]).is_file() \
                and abs(_video_duration(v["video"]) - length) <= 0.2:
            return v
    return None


def _sub_opts(data: dict, st: dict | None = None) -> tuple[str, str, str]:
    st = st or {}
    lang = str(data.get("language") or st.get("language") or "fr")
    style = data.get("style") or st.get("style")
    style = style if style in ("classic", "tiktok", "keywords", "buildup") else "tiktok"
    return lang, style, "better"


@app.get("/api/subs/latest")
def api_subs_latest():
    """The saved subtitles to put back on a new export: the newest ones that were corrected by hand
    (their text differs from what was heard), else the newest ones."""
    from wanncuts import subsfile
    video = str(request.args.get("video") or "").strip().strip('"')
    if not video or not Path(video).is_file():
        return jsonify({"path": ""})
    name = session.safe_name(request.args.get("name"), "") if request.args.get("name") else ""
    st = _cur()
    bases = [_base_for_video(video)] + ([st["base"]] if st else [])
    found = []
    for base in bases:
        for f in (Path(base) / config.OUTPUT_DIRNAME).glob("*/*" + subsfile.SUFFIX):
            m = re.match(r"(.+)_V(\d+)$", f.parent.name)
            if not m or (name and m.group(1).lower() != name.lower()):
                continue
            try:
                d = subsfile.load(f)
                said = subsfile._norm("".join(w["text"] for w in d["words"]))
                shown = subsfile._norm("".join(c["text"] for c in d["cues"]))
                found.append((said != shown, f.stat().st_mtime, str(f), m.group(1)))
            except (ValueError, KeyError, OSError):
                continue
        if found:
            break
    if not found:
        return jsonify({"path": ""})
    _, _, path, project = max(found)
    return jsonify({"path": path, "name": project})


@app.post("/api/subs/run")
def api_subs_run():
    data = request.get_json(force=True) or {}
    video = str(data.get("video") or "").strip().strip('"')
    if not video or not Path(video).is_file():
        return jsonify({"error": "Choose the video to subtitle first."}), 400
    name = session.safe_name(data.get("name"), Path(video).stem)
    lang, style, quality = _sub_opts(data)
    saved = str(data.get("saved") or "").strip().strip('"')
    norm = bool(data.get("normalize"))
    source = lambda: _normalized_copy(video) if norm else video  # noqa: E731
    if saved:
        from wanncuts import subsfile
        try:
            old = subsfile.load(saved)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        job = lambda: _run_saved_subs(name, source(), old, quality)  # noqa: E731
    elif data.get("audio_fix") == "on":
        job = lambda: _run_clean_subs(name, video, lang, style, quality)  # noqa: E731
    else:
        job = lambda: _run_subs(name, source(), lang, style, quality)  # noqa: E731
    if not start_job("subs", job):
        return _busy()
    return jsonify({"ok": True})


# ---- clips: a separate section, picks moments that fit a campaign's rules ----
CLIPS: dict = {"result": None, "cut": None}


def _clips_view() -> dict:
    r, cut = CLIPS["result"], CLIPS["cut"]
    if not r:
        return {"empty": True}
    return {"video": r["video"], "duration": r["duration"], "rules": r.get("rules", ""),
            "clips": r["clips"], "cut": cut}


def _run_clips_find(video: str, rules: str, count: int | None, lang: str, feedback: str, prior: dict | None) -> dict:
    from wanncuts import clips
    cfg = config.load_config()
    path = clips.fetch_video(video, _progress)
    r = clips.find_clips(path, rules, count, lang, feedback, cfg.get("api_key", ""), cfg.get("model"),
                         _progress, prior=prior)
    CLIPS.update(result=r, cut=None)
    MEDIA_OK.add(str(Path(path).resolve()))
    return _clips_view()


@app.post("/api/clips/find")
def api_clips_find():
    from wanncuts import clips
    data = request.get_json(force=True) or {}
    prior = CLIPS["result"] if data.get("repick") else None
    if data.get("repick") and not prior:
        return jsonify({"error": "Find clips first, then ask for a change."}), 400
    video = prior["video"] if prior else str(data.get("video") or "").strip().strip('"')
    if not video:
        return jsonify({"error": "Choose the video first (a file, or a link)."}), 400
    if not config.load_config().get("api_key"):
        return jsonify({"error": "Clips needs your Claude API key. Add it in Settings (top right)."}), 400
    try:
        count = int(data.get("count") or 0) or None
    except (TypeError, ValueError):
        count = None
    lang = str(data.get("language") or "fr")
    rules, feedback = str(data.get("rules") or ""), str(data.get("feedback") or "")
    if not start_job("clips", lambda: _run_clips_find(video, rules, count, lang, feedback, prior)):
        return _busy()
    return jsonify({"ok": True})


def _run_clips_cut(keep: list[str], vertical: bool, subs: bool, style: str = "tiktok",
                   title: str = "", title2: str = "") -> dict:
    from wanncuts import clips
    out = clips.cut_clips(CLIPS["result"], keep, vertical, subs, _progress, style, title, title2)
    for f in out["files"]:
        MEDIA_OK.add(str(Path(f).resolve()))
    CLIPS["cut"] = out
    return _clips_view()


@app.post("/api/clips/cut")
def api_clips_cut():
    data = request.get_json(force=True) or {}
    if not CLIPS["result"]:
        return jsonify({"error": "Find clips first."}), 400
    keep = [str(x) for x in (data.get("keep") or [])]
    if not keep:
        return jsonify({"error": "Tick at least one clip to cut."}), 400
    if not start_job("clips-cut", lambda: _run_clips_cut(keep, bool(data.get("vertical", True)),
                                                         bool(data.get("subtitles", True)),
                                                         str(data.get("style") or "tiktok"),
                                                         str(data.get("title") or "").strip(),
                                                         str(data.get("title2") or "").strip())):
        return _busy()
    return jsonify({"ok": True})


def _run_titlecard(video: str, name: str, sub: str) -> dict:
    from wanncuts import titlecard
    out = titlecard.add_title_card(video, name, sub, _progress)
    MEDIA_OK.add(str(Path(out).resolve()))
    return {"video": out, "file": Path(out).name, "folder": str(Path(out).parent)}


@app.post("/api/titlecard")
def api_titlecard():
    data = request.get_json(force=True) or {}
    video = str(data.get("video") or "")
    if not video or not Path(video).is_file():
        return jsonify({"error": "Make a video first, then add the title card to it."}), 400
    name, sub = str(data.get("name") or "").strip(), str(data.get("sub") or "").strip()
    if not name:
        return jsonify({"error": "Type a name for the title card."}), 400
    if not start_job("titlecard", lambda: _run_titlecard(video, name, sub)):
        return _busy()
    return jsonify({"ok": True})


CONVERT: dict = {"result": None}


def _run_convert(path: str, fmt: str, quality: int, size: int, exif: bool, raw: str) -> dict:
    from wanncuts import convert
    res = convert.convert_files(path, fmt, quality, size, exif, raw, _progress)
    CONVERT["result"] = res
    return {k: res[k] for k in ("done", "failed", "out_dir", "note", "developed", "fallback")}


@app.post("/api/convert")
def api_convert():
    from wanncuts import convert
    data = request.get_json(force=True) or {}
    path = str(data.get("path") or "").strip().strip('"')
    try:
        n = len(convert.list_inputs(path))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not n:
        return jsonify({"error": "No photos found there. WannCuts converts RAW, HEIC, JPEG, PNG and WebP."}), 400
    fmt = str(data.get("format") or "jpeg")
    if fmt not in convert.FORMATS:
        return jsonify({"error": "Pick JPEG, PNG or WebP as the output format."}), 400
    def num(k, d):
        try:
            return int(float(data.get(k)))
        except (TypeError, ValueError):
            return d
    if not start_job("convert", lambda: _run_convert(path, fmt, num("quality", 92), num("size", 0),
                                                     bool(data.get("exif", True)), str(data.get("raw") or "full"))):
        return _busy()
    return jsonify({"ok": True, "count": n})


@app.post("/api/convert/open")
def api_convert_open():
    res = CONVERT["result"]
    if not res or not Path(res["out_dir"]).exists():
        abort(404)
    _open_folder(res["out_dir"])
    return jsonify({"ok": True})


@app.get("/api/clips/state")
def api_clips_state():
    return jsonify(_clips_view())


@app.post("/api/clips/open")
def api_clips_open():
    cut = CLIPS["cut"]
    if not cut or not Path(cut["out_dir"]).exists():
        abort(404)
    _open_folder(cut["out_dir"])
    return jsonify({"ok": True})


# ---- updates from GitHub ----
def _git(*args, timeout: int = 30) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    kw = {"creationflags": 0x08000000} if sys.platform == "win32" else {}   # no console window
    return subprocess.run(["git", *args], cwd=str(config.APP_DIR), capture_output=True, text=True,
                          timeout=timeout, env=env, **kw)


@app.get("/api/update/check")
def api_update_check():
    import shutil as _sh
    if not _sh.which("git"):
        return jsonify({"git": False, "message": "Install Git for Windows (git-scm.com) to get updates."})
    if not (config.APP_DIR / ".git").exists():
        return jsonify({"git": True, "linked": False,
                        "message": "Not linked to GitHub yet. Click Update now once to link it."})
    try:
        ver = _git("rev-parse", "--short", "HEAD").stdout.strip()
        f = _git("fetch", "-q", "origin", "main", timeout=40)
        if f.returncode != 0:
            return jsonify({"git": True, "linked": True, "version": ver,
                            "message": "Could not reach GitHub. Click Update now to log in or retry."})
        behind = int((_git("rev-list", "--count", "HEAD..origin/main").stdout or "0").strip() or 0)
    except Exception as e:
        return jsonify({"git": True, "linked": True, "message": f"Could not check: {e}"})
    return jsonify({"git": True, "linked": True, "version": ver, "behind": behind,
                    "message": (f"{behind} update{'s' if behind > 1 else ''} available." if behind
                                else "You have the latest version.")})


@app.post("/api/update")
def api_update():
    if JOB.get("running"):
        return jsonify({"error": "Wait for the current task to finish first."}), 409
    bat = config.APP_DIR / "update.bat"
    if sys.platform != "win32" or not bat.exists():
        return jsonify({"error": "Run update.bat in the WannCuts folder."}), 400
    subprocess.Popen(["cmd", "/c", str(bat)], cwd=str(config.APP_DIR), creationflags=0x00000010)  # new console
    threading.Timer(1.0, lambda: os._exit(0)).start()   # free the folder so it can be updated
    return jsonify({"ok": True})


FFMPEG_ZIP = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"


@app.get("/api/gpu")
def api_gpu():
    return jsonify(config.gpu_status())


@app.post("/api/gpu/get-ffmpeg")
def api_gpu_get_ffmpeg():
    """Download a full ffmpeg build (graphics card encoders, subtitles library) into WannCuts/ffmpeg."""
    if sys.platform != "win32":
        return jsonify({"error": "This download is for Windows."}), 400

    def work():
        import zipfile
        import requests as rq
        dest = config.APP_DIR / "ffmpeg"
        tmp = config.WORK_DIR / "ffmpeg_download.zip"
        config.WORK_DIR.mkdir(exist_ok=True)
        _progress("Downloading ffmpeg (about 150 MB)", 0.01)
        with rq.get(FFMPEG_ZIP, stream=True, timeout=60) as r:
            r.raise_for_status()
            total = int(r.headers.get("content-length") or 0)
            got = 0
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
                    got += len(chunk)
                    if total:
                        _progress(f"Downloading ffmpeg ({got >> 20} / {total >> 20} MB)", 0.9 * got / total)
        _progress("Unpacking", 0.92)
        shutil.rmtree(dest, ignore_errors=True)
        with zipfile.ZipFile(tmp) as z:
            for m in z.namelist():   # keep only bin/ffmpeg.exe and bin/ffprobe.exe, without the top folder
                parts = m.split("/")
                if len(parts) >= 3 and parts[-2] == "bin" and parts[-1] in ("ffmpeg.exe", "ffprobe.exe"):
                    (dest / "bin").mkdir(parents=True, exist_ok=True)
                    with z.open(m) as src, open(dest / "bin" / parts[-1], "wb") as out:
                        shutil.copyfileobj(src, out)
        tmp.unlink(missing_ok=True)
        if not (dest / "bin" / "ffmpeg.exe").exists():
            raise RuntimeError("The download did not contain ffmpeg.exe.")
        config._ffmpeg_cache = None
        config._gpu.update(probed=False, codec=None, failed=False)
        _progress("Testing the graphics card", 0.97)
        return {"gpu": config.gpu_status()}

    if not start_job("ffmpeg", work):
        return _busy()
    return jsonify({"ok": True})


@app.get("/api/styles")
def api_styles():
    return jsonify({"styles": styles.list_styles()})


@app.post("/api/styles/save")
def api_styles_save():
    data = request.get_json(force=True) or {}
    st = _cur()
    if not st or st["kind"] != "edit":
        return jsonify({"error": "Open an edit to save its style."}), 400
    try:
        items = styles.save(styles.from_plan(str(data.get("name") or ""), st["plan"], st["settings"],
                                             str(data.get("note") or "")))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"styles": items})


@app.post("/api/styles/delete")
def api_styles_delete():
    return jsonify({"styles": styles.delete(str((request.get_json(force=True) or {}).get("name") or ""))})


@app.get("/api/brands")
def api_brands():
    return jsonify({"brands": brand.list_brands(), "positions": brand.POSITIONS})


@app.post("/api/brands/save")
def api_brands_save():
    data = request.get_json(force=True) or {}
    try:
        b = brand.save(data.get("brand") or {}, data.get("logo_src") or None, data.get("old_name") or None)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"Could not save the brand: {e}"}), 400
    return jsonify({"brand": b, "brands": brand.list_brands()})


@app.post("/api/brands/delete")
def api_brands_delete():
    brand.delete(str((request.get_json(force=True) or {}).get("name") or ""))
    return jsonify({"brands": brand.list_brands()})


@app.get("/brandlogo")
def api_brands_logo():
    b = brand.get(request.args.get("name"))
    if not b or not b.get("logo") or not Path(b["logo"]).exists():
        abort(404)
    return send_file(b["logo"])


@app.get("/api/session")
def api_session():
    return jsonify(_view())


@app.post("/api/session/open")
def api_session_open():
    body = request.get_json(force=True) or {}
    path = str(body.get("path") or "").strip()
    if not path:
        return jsonify({"error": "Choose a WannCuts_output folder or a version folder."}), 400
    try:
        versions, idx = session.open_path(path, str(body.get("name") or ""))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    SESSION["versions"], SESSION["cur"] = versions, idx
    for st in versions:
        _allow_media(st)
    return jsonify(_view())


def _notes_file(st: dict) -> Path:
    """Private notes of one project, saved in its output folder. Never sent to the review page."""
    return session.output_root(st["base"]) / f"{st['name']}_notes.txt"


@app.get("/api/notes")
def api_notes():
    st = _cur()
    if not st:
        return jsonify({"file": "", "text": ""})
    f = _notes_file(st)
    return jsonify({"file": str(f), "text": f.read_text(encoding="utf-8") if f.is_file() else ""})


@app.get("/api/notes/remote")
def api_notes_remote():
    """Notes added from another device through the private review link."""
    from wanncuts import review
    st = _cur()
    link = review.link_id(st["base"], st["name"], create=False) if st and st.get("base") else ""
    if not link:
        return jsonify({"url": "", "notes": []})
    try:
        url = review.private_url(link)
    except ValueError:
        return jsonify({"url": "", "notes": []})
    try:
        return jsonify({"url": url, "notes": review.private_notes(link)})
    except Exception as e:  # offline, or the site is not updated yet
        return jsonify({"url": url, "notes": [], "error": f"Impossible de lire les notes du site : {e}"})


@app.post("/api/notes")
def api_notes_save():
    data = request.get_json(force=True) or {}
    st = _cur()
    # the file name is sent back so that notes typed for one project can't land in another
    if not st or str(_notes_file(st)) != data.get("file"):
        return jsonify({"error": "Another project is open: these notes were not saved."}), 409
    try:
        _notes_file(st).write_text(str(data.get("text") or "")[:20000], encoding="utf-8")
    except OSError as e:
        return jsonify({"error": f"Could not save the notes: {e}"}), 400
    return jsonify({"ok": True})


@app.post("/api/version/select")
def api_version_select():
    try:
        k = int((request.get_json(force=True) or {}).get("index"))
    except Exception:
        k = -1
    if not 0 <= k < len(SESSION["versions"]):
        return jsonify({"error": "That version does not exist."}), 400
    SESSION["cur"] = k
    return jsonify(_view())


@app.post("/api/version/modify")
def api_version_modify():
    data = request.get_json(force=True) or {}
    st = _cur()
    if not st:
        return jsonify({"error": "Nothing to modify yet."}), 400
    S = dict(st)
    if S["kind"] == "subs":
        cues = data.get("cues") if isinstance(data.get("cues"), list) else None
        if not cues:
            return jsonify({"error": "There are no subtitle lines."}), 400
        lang, style, quality = _sub_opts(data, S)
        job = lambda: _run_subs(S["name"], S["source"], lang, style, quality, cues, S.get("words"))  # noqa: E731
    else:
        feedback = str(data.get("feedback") or "").strip()
        if not feedback:
            return jsonify({"error": "Write what should change."}), 400
        if not config.load_config().get("api_key"):
            return jsonify({"error": "Modifying with a prompt needs a Claude API key (Settings)."}), 400
        if S["kind"] == "edit":
            job = lambda: _run_edit(S["name"], S["folder"], S["prompt"], S["settings"], S["ref_src"],  # noqa: E731
                                    S["music"], S["raw"], feedback, S.get("reference"), S.get("history"),
                                    S.get("used_pairs"))
        else:
            job = lambda: _run_finish(S["name"], S["source"], S["prompt"], S["settings"], S["music"],  # noqa: E731
                                      S["raw"], feedback, S.get("an"), S.get("history"))
    if not start_job(S["kind"], job):
        return _busy()
    return jsonify({"ok": True})


def _subs_geometry(st: dict) -> tuple[int, int]:
    """Frame size the subtitles are drawn for (after black bars are cropped). Older versions did not store it."""
    if not st.get("size"):
        info = config.probe(st["source"])
        w, h = info["width"], info["height"]
        if abs(info.get("rotation", 0)) in (90, 270):
            w, h = h, w
        crop = config.detect_bars(st["source"], float(info.get("duration") or 0))
        st["size"] = [crop[0], crop[1]] if crop else [w, h]
        st["crop"] = list(crop) if crop else None
        try:
            session.save(st)
        except OSError:
            pass
    return int(st["size"][0]), int(st["size"][1])


@app.get("/api/subs/geometry")
def api_subs_geometry():
    st = _cur()
    if not st or st["kind"] != "subs":
        return jsonify({"error": "No subtitles open."}), 400
    w, h = _subs_geometry(st)
    return jsonify({"size": [w, h], "crop": st.get("crop")})


@app.post("/api/subs/preview")
def api_subs_preview():
    data = request.get_json(force=True) or {}
    st = _cur()
    if not st or st["kind"] != "subs" or not isinstance(data.get("cue"), dict):
        return jsonify({"error": "No subtitles open."}), 400
    w, h = _subs_geometry(st)
    style = data.get("style") if data.get("style") in ("classic", "tiktok", "keywords", "buildup") else st["style"]
    png = subtitles.preview_png(data["cue"], w, h, style)
    return app.response_class(png, mimetype="image/png", headers={"Cache-Control": "no-store"})


def _editor_data(st: dict) -> dict:
    """Rows for the hand editor, plus the shots that can be swapped in."""
    project = cull.load_project(st["folder"]) or {"items": []}
    by_id = {i["id"]: i for i in project["items"]}
    rows = []
    for s in st["plan"]["shots"]:
        it = by_id.get(s["id"], {})
        rows.append({"id": s["id"], "after": s["after"]["id"] if "after" in s else "", "kind": s["kind"],
                     "thumb": s.get("thumb"), "duration": round(s["duration"], 2),
                     "speed": s.get("speed", 1.0), "ramp": s.get("ramp", "none"),
                     "motion": s.get("motion") or "none", "transition": s.get("transition", "cut"),
                     "effect": s.get("effect", "none"), "strength": s.get("strength") or "",
                     "text": s.get("text", ""), "text_position": s.get("text_position", "bottom"),
                     "color": s.get("color"), "lock": bool(s.get("lock")), "said": s.get("said", ""),
                     "speech_from": s.get("speech_from"), "speech_dur": s.get("speech_dur"), "voice": s.get("voice"),
                     "start_offset": round(max(0.0, s.get("src_in", 0.0) - it.get("start", 0.0)), 3)
                     if s["kind"] == "video" and "after" not in s else 0.0})
    pool = []
    for i in project["items"]:
        if not i.get("keep"):
            continue
        MEDIA_OK.add(str(Path(i["path"]).resolve()))   # so the editor can preview the source
        pool.append({"id": i["id"], "kind": i["kind"], "thumb": i.get("thumb"), "tag": i.get("tag", ""),
                     "speech": bool(i.get("speech")), "said": i.get("text", ""), "path": i["path"],
                     "name": i.get("name", ""), "start": i.get("start", 0.0), "end": i.get("end", 0.0),
                     "src_duration": i.get("src_duration") or 0.0, "minute": i.get("minute")})
    for r in rows:
        it = by_id.get(r["id"], {})
        r.update(path=it.get("path", ""), start=it.get("start", 0.0), end=it.get("end", 0.0),
                 src_duration=it.get("src_duration") or 0.0, tag=it.get("tag", ""), speech=bool(it.get("speech")))
    return {"rows": rows, "pool": pool, "intensity": st["plan"].get("intensity", "medium"), "video": st.get("video", ""),
            "look": st["plan"]["look"],
            "options": {"motion": planner.MOTIONS, "transition": planner.TRANSITIONS, "effect": planner.EFFECTS,
                        "strength": planner.STRENGTHS, "look": planner.LOOKS, "ramp": planner.RAMPS}}


@app.get("/api/version/editor")
def api_version_editor():
    st = _cur()
    if not st or st["kind"] != "edit":
        return jsonify({"error": "Open an edit first."}), 400
    return jsonify(_editor_data(st))


@app.post("/api/version/manual")
def api_version_manual():
    data = request.get_json(force=True) or {}
    st = _cur()
    if not st or st["kind"] != "edit":
        return jsonify({"error": "Open an edit first."}), 400
    rows = data.get("rows")
    if not isinstance(rows, list) or not rows:
        return jsonify({"error": "The edit needs at least one shot."}), 400
    keep = ("id", "duration", "speed", "ramp", "start_offset", "motion", "transition", "effect", "strength",
            "text", "text_position", "color", "speech_from", "speech_dur", "voice")
    shots = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("id"):
            continue
        s = {k: r.get(k) for k in keep if r.get(k) not in (None, "")}
        if r.get("after"):
            s["before_after_with"] = r["after"]
        shots.append(s)
    S = dict(st)
    raw = dict(S["raw"])
    raw["shots"] = shots
    if data.get("intensity") in planner.STRENGTHS:
        raw["intensity"] = data["intensity"]
    if data.get("look") in planner.LOOKS:
        raw["look"] = data["look"]
    job = lambda: _run_edit(S["name"], S["folder"], S["prompt"], S["settings"], S["ref_src"],  # noqa: E731
                            S["music"], S["raw"], "", S.get("reference"), S.get("history"),
                            S.get("used_pairs"), manual_raw=raw)
    if not start_job("edit", job):
        return _busy()
    return jsonify({"ok": True})


@app.post("/api/version/subtitle")
def api_version_subtitle():
    data = request.get_json(force=True) or {}
    st = _cur()
    if not st or not st.get("video") or not Path(st["video"]).exists():
        return jsonify({"error": "There is no video to subtitle yet."}), 400
    S = dict(st)
    lang, style, quality = _sub_opts(data)
    old = _earlier_subs(S["video"])
    if old:   # same video length: keep the corrected lines, their colors and sizes
        lang, style = old.get("language") or lang, old.get("style") or style
    if not start_job("subs", lambda: _run_subs(S["name"], S["video"], lang, style, quality,
                                               old and old["cues"], old and old.get("words"))):
        return _busy()
    return jsonify({"ok": True})


@app.get("/media")
def media():
    p = Path(request.args.get("path", ""))
    if not p.exists() or str(p.resolve()) not in MEDIA_OK:
        abort(404)
    return send_file(p, conditional=True)


def _video_duration(path: str) -> float:
    import cv2
    cap = cv2.VideoCapture(path)
    try:
        fps, n = cap.get(cv2.CAP_PROP_FPS) or 30.0, cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        return float(n / fps) if n else 0.0
    finally:
        cap.release()


@app.post("/api/review/send")
def api_review_send():
    """Upload the current version to the client review page (one link per project, one entry per version)."""
    from wanncuts import review
    note = str((request.get_json(silent=True) or {}).get("note") or "").strip()[:500]
    st = _cur()
    if not st or not st.get("video") or not Path(st["video"]).exists():
        return jsonify({"error": "No video in this version."}), 400
    try:
        review.site()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    def work():
        link = review.link_id(st["base"], st["name"])
        dur = _video_duration(st["video"])
        _progress("Preparing the video", 0.03)
        path = review.review_copy(st["video"], dur, Path(st["out_dir"]), _progress)
        try:
            res = review.upload(link, int(st["n"]), path, st["name"], f"Version {st['n']}", dur, _progress, note)
        finally:
            if path.name == "_review_copy.mp4":
                path.unlink(missing_ok=True)
        st["review"] = {"id": link, "url": res["url"], "n": st["n"]}
        session.save(st)
        return res

    if not start_job("review", work):
        return _busy()
    return jsonify({"ok": True})


def _review_status(base: str | None, name: str | None, n) -> dict:
    from wanncuts import review
    cfg = config.load_config()
    out = {"configured": bool(cfg.get("review_site") and cfg.get("review_key"))}
    if not base or not name or not out["configured"]:
        return out
    link = review.link_id(base, name, create=False)
    if not link:
        return out
    out.update(link=link, url=review.site()[0] + "/review/" + link, n=n)
    try:
        data = review.fetch(link)
    except Exception as e:  # offline, site down: keep the rest of the page working
        out["error"] = f"Could not reach the review page: {e}"
        return out
    out.update(versions=data.get("versions") or [], comments=data.get("comments") or [],
               approvals=data.get("approvals") or [])
    return out


@app.get("/api/review/status")
def api_review_status():
    st = _cur()
    return jsonify(_review_status(st and st["base"], st and st["name"], st and st["n"]))


@app.post("/api/review/sendfile")
def api_review_sendfile():
    """Send any video file (e.g. a DaVinci export) to a client review link, without changing it."""
    from wanncuts import review
    data = request.get_json(force=True) or {}
    video = str(data.get("video") or "").strip().strip('"')
    name = str(data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Type a name for the client or the project (it names the review link)."}), 400
    if not video or not Path(video).is_file():
        return jsonify({"error": "Choose the video file to send."}), 400
    try:
        review.site()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not start_job("review", lambda: review.send_file(video, name, _progress)):
        return _busy()
    return jsonify({"ok": True})


@app.post("/api/review/filestatus")
def api_review_filestatus():
    data = request.get_json(force=True) or {}
    video, name = str(data.get("video") or "").strip().strip('"'), str(data.get("name") or "").strip()
    return jsonify(_review_status(str(Path(video).parent) if video else None, name or None, None))


@app.post("/api/review/resolve")
def api_review_resolve():
    from wanncuts import review
    data = request.get_json(force=True) or {}
    st = _cur()
    link = st and review.link_id(st["base"], st["name"], create=False)
    if not link:
        abort(404)
    try:
        review.resolve(link, str(data.get("cid", ""))[:20], bool(data.get("done")))
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    return jsonify({"ok": True})


BA_LAST: dict = {}


@app.post("/api/beforeafter")
def api_beforeafter():
    """Export a before/after pair as a swipe video, a split image and a 2-photo carousel."""
    from wanncuts import beforeafter
    data = request.get_json(force=True) or {}
    project = cull.load_project(str(data.get("folder", "")))
    if not project:
        return jsonify({"error": "Analyze a folder first."}), 400
    by_id = {i["id"]: i for i in project["items"]}
    b, a = by_id.get(str(data.get("before"))), by_id.get(str(data.get("after")))
    if not b or not a or b is a:
        return jsonify({"error": "Pick two different shots: one before, one after."}), 400
    aspect = data.get("aspect") if data.get("aspect") in beforeafter.SIZES else "4:5"
    labels = (str(data.get("label_before") or "")[:14], str(data.get("label_after") or "")[:14])
    outputs = tuple(o for o in (data.get("outputs") or []) if o in ("slider", "split", "carousel")) or ("slider",)
    name = session.safe_name(str(data.get("name") or ""), Path(project["folder"]).name)

    def work():
        root = session.output_root(project["folder"]) / f"{name}_avant-apres"
        root.mkdir(parents=True, exist_ok=True)
        n = 1 + max([int(m.group(1)) for p in root.iterdir() if (m := re.match(r".*_BA(\d+)_", p.name))], default=0)
        res = beforeafter.export(b, a, root, f"{name}_BA{n}", aspect, labels, bool(data.get("align", True)),
                                 outputs, _progress)
        for f in res["files"].values():
            MEDIA_OK.add(str(Path(f).resolve()))
        BA_LAST["dir"] = str(root)
        return res

    if not start_job("beforeafter", work):
        return _busy()
    return jsonify({"ok": True})


@app.post("/api/beforeafter/open")
def api_beforeafter_open():
    d = BA_LAST.get("dir")
    if not d or not Path(d).exists():
        abort(404)
    _open_folder(d)
    return jsonify({"ok": True})


def _open_folder(out: str) -> None:
    if sys.platform == "win32":
        os.startfile(out)  # noqa: S606 - opens the folder in Explorer
    elif sys.platform == "darwin":
        subprocess.Popen(["open", out])
    else:
        subprocess.Popen(["xdg-open", out])


@app.post("/api/open")
def api_open():
    st = _cur()
    out = st and st.get("out_dir")
    if not out or not Path(out).exists():
        abort(404)
    if sys.platform == "win32":
        os.startfile(out)  # noqa: S606 - opens the output folder in Explorer
    elif sys.platform == "darwin":
        subprocess.Popen(["open", out])
    else:
        subprocess.Popen(["xdg-open", out])
    return jsonify({"ok": True})


def _port_free(port: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        try:
            sk.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _running_wanncuts(port: int) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/ping", timeout=1.5) as r:
            return r.read().decode().strip() == "wanncuts"
    except Exception:
        return False


@app.get("/ping")
def ping():
    return "wanncuts"


@app.post("/api/quit")
def api_quit():
    if JOB.get("running"):
        return jsonify({"error": "A task is still running. Wait for it to finish first."}), 409
    threading.Timer(0.5, lambda: os._exit(0)).start()
    return jsonify({"ok": True})


def main() -> None:
    config.WORK_DIR.mkdir(exist_ok=True)
    if sys.stdout is None or sys.stderr is None:   # started without a window (WannCuts.vbs): log to a file
        log = open(config.WORK_DIR / "wanncuts.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
    for p in range(PORT, PORT + 40):   # already running? just reopen the page
        if not _port_free(p) and _running_wanncuts(p):
            if not os.environ.get("WANNCUTS_NO_BROWSER"):
                webbrowser.open(f"http://127.0.0.1:{p}/")
            print(f"WannCuts is already running at http://127.0.0.1:{p}/")
            return
    port = next((p for p in range(PORT, PORT + 40) if _port_free(p)), PORT)
    url = f"http://127.0.0.1:{port}/"
    if port != PORT:
        print(f"\n  Note: another program (probably an older WannCuts that is still open) is using port {PORT}."
              f"\n  This WannCuts uses port {port} instead. Close the old one, or end it in Task Manager (Python).")
    print(f"\n  WannCuts is running at {url}\n  Keep this window open while you use it. Close it to quit.\n")
    if not os.environ.get("WANNCUTS_NO_BROWSER"):
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        from waitress import serve

        serve(app, host="127.0.0.1", port=port, threads=8, _quiet=True)
    except ImportError:
        app.run(host="127.0.0.1", port=port, threaded=True, debug=False)


if __name__ == "__main__":
    main()
