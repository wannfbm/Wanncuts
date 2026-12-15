# Clips Section Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A separate "Clips" section in WannCuts: paste a video and campaign rules, Claude picks fitting moments from the transcript, the app cuts them into 9:16 subtitled clips.

**Architecture:** New `wanncuts/clips.py` holds all logic (download, pick, snap, cut). Three small route groups in `app.py` reuse the shared `JOB` runner. A new header switch `Editing | Clips` shows a new `<div class="page" data-page="clips">` in `static/index.html`; the existing mode row and result area are hidden while Clips is active.

**Tech Stack:** Python 3.11, Flask, ffmpeg via `config.run_ffmpeg`, `subtitles.transcribe`/`subtitles.burn`, `planner.call_claude`, yt-dlp, pytest (added as dev-only; not in requirements.txt).

**Spec:** `docs/superpowers/specs/2026-12-15-clips-section-design.md`

## Global Constraints

- Clips is a completely separate section: no new button in the `#modes` nav, no use of the edit `SESSION["versions"]`.
- Output folder: `<video folder>\WannCuts_output\<name>_clips\` with one mp4 per clip and `clips.csv` (title, start, end, reason).
- Default clip length 15-60 s when the rules state none; clips start and end on transcript phrase boundaries.
- One job at a time: use `start_job` and the existing progress bar.
- Default spoken language `fr`; default 9:16 crop on, subtitles on (style `tiktok`).
- Claude call is text-only (transcript + rules). Needs the API key; clear error if missing.
- Theme: existing orange accent / cool grey CSS variables. No new dependencies.

## Review Focus

- Video with no speech: show "No speech was found", do not call Claude.
- Rules box empty: still works, using defaults and no rules check.
- Claude returns times outside the video or overlapping clips: clamp and drop overlaps.
- Link download fails (TikTok/Instagram): message tells user to save the file and pick it.
- Clip count request larger than what fits: return fewer, say so.
- Start of a run while another job is busy: existing "busy" response.

---

### Task 1: Pure helpers (snap, clamp, rules limits)

**Files:**
- Create: `wanncuts/clips.py`, `tests/test_clips.py`

**Interfaces:**
- Produces:
  - `parse_length_limits(rules: str) -> tuple[float, float]` (min, max seconds; default `(15.0, 60.0)`; reads phrases like "15-60 seconds", "under 45s", "at least 20 seconds")
  - `snap_clip(start: float, end: float, words: list[dict], duration: float, lo: float, hi: float) -> tuple[float, float] | None` (words are `{"t0","t1","text"}`; snaps start to the nearest word start, end to the nearest word end, clamps to `[0, duration]`, returns None if length falls outside `[lo, hi]`)
  - `clean_picks(picks: list[dict], words: list[dict], duration: float, lo: float, hi: float, limit: int | None) -> list[dict]` (applies `snap_clip`, drops overlaps keeping higher `score`, sorts by start, truncates to `limit`)

- [ ] **Step 1: Write failing tests** in `tests/test_clips.py`: `test_default_limits` (`parse_length_limits("")==(15.0,60.0)`), `test_limits_range` ("clips must be 20-45 seconds" → `(20.0,45.0)`), `test_limits_under` ("under 30s" → `(15.0,30.0)`), `test_snap_to_words` (start 10.4 snaps to the word starting at 10.3), `test_snap_rejects_short` (returns None for 5 s with lo=15), `test_clamp_to_duration`, `test_overlap_keeps_higher_score`, `test_limit_truncates`.
- [ ] **Step 2: Run** `python -m pytest tests/test_clips.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** the three functions in `wanncuts/clips.py` (regex for the limits; nearest-word snapping with `min(..., key=abs diff)`).
- [ ] **Step 4: Run** the tests again. Expected: all PASS.
- [ ] **Step 5: Commit** `git add wanncuts/clips.py tests/test_clips.py && git commit -m "clips: helpers for limits, snapping, overlap cleanup"`

### Task 2: Find clips (download, transcribe, ask Claude)

**Files:**
- Modify: `wanncuts/clips.py`, `tests/test_clips.py`

**Interfaces:**
- Consumes: Task 1 helpers; `subtitles.transcribe(video, language, style, quality, progress) -> {"words": [...], "duration": float, ...}`; `planner.call_claude(api_key, model, content, tool, system) -> dict`.
- Produces:
  - `fetch_video(src: str, progress) -> str` (returns a local path; if `src` is an existing file return it; if `http(s)` link download with yt-dlp into `config.WORK_DIR / "downloads"`; on failure raise `ValueError` saying to save the file and pick it)
  - `PICK_TOOL: dict` (Claude tool `pick_clips`, input `{"clips":[{"start":number,"end":number,"title":string,"reason":string,"rules_check":string,"score":number}]}`)
  - `find_clips(video: str, rules: str, count: int | None, language: str, feedback: str, api_key: str, model: str, progress) -> dict` returning `{"video","duration","clips":[{"id","start","end","title","reason","rules_check","score","keep":True}]}`

- [ ] **Step 1: Write failing tests** with `planner.call_claude` and `subtitles.transcribe` monkeypatched: `test_find_clips_snaps_and_numbers` (ids `C01`, `C02`, times snapped), `test_find_clips_no_speech_skips_claude` (transcribe raises `ValueError("No speech...")`, assert Claude not called and the error propagates), `test_find_clips_requires_key` (empty key raises `ValueError`), `test_fetch_video_bad_link_message`.
- [ ] **Step 2: Run** the new tests. Expected: FAIL.
- [ ] **Step 3: Implement** `fetch_video`, `PICK_TOOL`, `find_clips`. The prompt sends the transcript as lines `[mm:ss.s] text` grouped by `speech.phrases(words)`, the rules verbatim, the length limits from Task 1, the count (or "as many good ones as exist"), and `feedback` if any. System prompt: pick self-contained, high-impact moments; obey every rule; fill `rules_check` with the rules each clip satisfies.
- [ ] **Step 4: Run** all tests. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "clips: download, transcribe and pick clips with Claude"`

### Task 3: Cut clips

**Files:**
- Modify: `wanncuts/clips.py`, `tests/test_clips.py`

**Interfaces:**
- Consumes: Task 2 result dict; `config.run_ffmpeg`, `config.video_enc`, `subtitles.build_cues(words, "tiktok")`, `subtitles.burn(video, cues, style, progress, out_dir, out_name)`.
- Produces: `cut_clips(result: dict, keep_ids: list[str], vertical: bool, subtitles_on: bool, words: list[dict], progress) -> dict` returning `{"out_dir": str, "files": [str], "csv": str}`.

- [ ] **Step 1: Write failing test** `test_cut_clips_writes_csv_and_names` with ffmpeg and burn monkeypatched: files named `<name>_C01.mp4`; csv has header `title,start,end,reason` and one row per kept clip; unkept ids are skipped.
- [ ] **Step 2: Run** it. Expected: FAIL.
- [ ] **Step 3: Implement** `cut_clips`: per clip, ffmpeg trim (`-ss/-to`, re-encode with `config.video_enc`), 9:16 centre crop scaled to 1080x1920 when `vertical` (reuse `focus.py` only if it exposes a simple function; otherwise centre crop), then subtitles via cues shifted by `-start` when enabled. Write `clips.csv`.
- [ ] **Step 4: Run** all tests. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "clips: cut vertical subtitled clips and csv"`

### Task 4: Routes

**Files:**
- Modify: `app.py`

**Interfaces:**
- Consumes: Task 2 and 3 functions; `start_job`, `_progress`, `_busy`, `config.load_config()`.
- Produces: `POST /api/clips/find` (body `video, rules, count, language, feedback`; job result is the find dict, stored in module-level `CLIPS = {}`), `POST /api/clips/cut` (body `keep: [ids], vertical, subtitles`), `GET /api/clips/state` (returns `CLIPS` plus the last cut result), `POST /api/clips/open` (opens the output folder using `_open_folder`). Paths allowed for preview are added to `MEDIA_OK` so `/media` can play them.

- [ ] **Step 1:** Add the four routes mirroring `api_subs_run` (400 with `{"error": ...}` when the video is missing, `_busy()` when a job runs).
- [ ] **Step 2: Verify** with Flask's test client: `python -c` script posting to `/api/clips/find` without a video returns 400, and `/api/clips/state` returns JSON. Expected: 400 and 200.
- [ ] **Step 3: Commit** `git commit -am "clips: api routes"`

### Task 5: Clips page and header switch

**Files:**
- Modify: `static/index.html`

**Interfaces:**
- Consumes: Task 4 routes; existing helpers `api()`, `$()`, `showErr()`, job polling used by subtitles.
- Produces: header switch `#sections` with buttons `data-section="edit"` and `data-section="clips"` placed before the Settings button; section `<div class="mode-page" id="clipsPage" hidden>`.

- [ ] **Step 1:** Add the switch and, in `setSection(s)`, hide `#modes`, all `main > .mode` and `#resultSec` when `s=="clips"`; show them again (via the existing `setMode`) when `s=="edit"`. Remember the choice in `localStorage` under `wcSection`.
- [ ] **Step 2:** Build the page: video path + Browse (reuse the browse dialog used by `btnSubBrowse`), tall "Campaign rules" textarea, clip count select (Auto, 3, 5, 10, 15), language select, 9:16 and subtitles checkboxes, "Find clips" button, results list (checkbox, title, start-end and length, reason, rules check, small `<video>` preview seeking to `start`), feedback box with "Re-pick", "Cut selected clips", "Open folder".
- [ ] **Step 3:** Wire the buttons to the routes and reuse the shared progress bar and error box pattern.
- [ ] **Step 4: Verify by running the app** (`python app.py`, open in the built-in browser): switch to Clips, confirm the Edit nav disappears and returns on switching back; with a short sample video and no API key, "Find clips" shows the key error; with the key, clips list appears; "Cut selected clips" produces files in `_clips`. Expected: all behave as described.
- [ ] **Step 5: Commit** `git commit -am "clips: separate section with its own page"`

### Task 6: Docs and push

**Files:**
- Modify: `README.txt`

- [ ] **Step 1:** Add a "Clips (separate section)" paragraph to README.txt (switch location, rules box, output folder, link limits).
- [ ] **Step 2: Commit and push** to a branch `clips-section`; tell the user to update via the Update button after merging to the default branch.
