# Effects pack Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans.

**Goal:** Add build-up captions, a name title card and a gym look to WannCuts.
**Architecture:** `subtitles.py` gets a `buildup` style (cue builder + renderer branch); `render.LOOKS`/`planner.LOOKS` get `gym`; new `wanncuts/titlecard.py` makes the card PNG and overlays it in one ffmpeg pass; app routes + index.html expose them.
**Tech Stack:** Python, Flask, Pillow, ffmpeg, pytest.
**Spec:** docs/superpowers/specs/2026-12-16-effects-pack-design.md

## Global Constraints
- Windows ffmpeg build has no libass: draw text as PNG overlays only.
- UI text in plain English, no jargon. Do not push to main without the user's explicit yes.

## Review Focus
- Empty/one-word phrase in build-up; very long words; punctuation-only words.
- Title card with empty second line, very long name, non-ASCII (é), landscape and vertical video.
- Video without audio for the title pass.

### Task 1: Build-up captions
**Files:** Modify `wanncuts/subtitles.py`, `wanncuts/clips.py`, `app.py`, `static/index.html`; Test `tests/test_effects.py`
**Interfaces:** Produces `build_cues(words, "buildup")` -> cues `{start,end,text}` where texts accumulate within a phrase; `_cue_png(..., style="buildup")`.
- [ ] Test `test_buildup_accumulates`: words "taking a step forward" 0.0-1.0 -> texts `["taking","taking a","taking a step","taking a step forward"]`, start of each = word t0, ends non-overlapping.
- [ ] Test `test_buildup_resets_on_pause`: gap 1.0 s starts a new phrase whose first text is one word.
- [ ] Test `test_buildup_max_six_words`.
- [ ] Test `test_cue_png_buildup_draws_pixels` (image has non-transparent pixels, all in lower half).
- [ ] Implement, add `buildup` to style whitelists in app.py (`_sub_opts`, preview), the `subStyle` select, and `cut_clips(..., style="tiktok")` + Clips page select.
- [ ] Run `pytest -q`; commit.

### Task 2: Gym look
**Files:** Modify `wanncuts/render.py`, `wanncuts/planner.py`; Test `tests/test_effects.py`
- [ ] Test `test_gym_look_in_both_lists` and `test_gym_look_runs_in_ffmpeg` (apply chain to a 1 s lavfi clip, exit 0).
- [ ] Add `"gym"` to `render.LOOKS` and `planner.LOOKS`; run tests; commit.

### Task 3: Name title card
**Files:** Create `wanncuts/titlecard.py`; Modify `app.py`, `wanncuts/clips.py`, `static/index.html`; Test `tests/test_effects.py`
**Interfaces:** `title_png(name, sub, w, h, out) -> Path`; `add_title_card(video, name, sub, progress, out=None) -> str` (writes `<stem>_titled.mp4` next to the video, returns path); route `POST /api/titlecard {video,name,sub}`; `cut_clips(..., title="", title2="")`.
- [ ] Test `test_title_png_size_and_pixels` (vertical + landscape, `é`, long name shrinks to fit width, empty sub OK).
- [ ] Test `test_add_title_card_real_ffmpeg` (lavfi clip with and without audio -> output exists, same size, frame at 0.8 s differs from the plain clip, frame at 4 s equal).
- [ ] Implement; wire route, result-panel button, Clips fields; run all tests; commit.

### Final
- [ ] Real-ffmpeg demo screenshots of each effect; headless UI check; whole-branch self-review; ask user before pushing.
