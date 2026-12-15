# Clips section (design)

## Intent and why
Antoine does paid clipping (Content Rewards campaigns). He pastes a long video and the
campaign's rules, and WannCuts finds the moments that fit those rules and cuts them into
ready-to-post vertical clips. The rules do the filtering, so he doesn't hunt for moments by hand.

## Goals
- A completely separate section of the app from editing/tri: its own page, own backend module,
  own output folder. It shares only the app shell, settings (API key), job/progress bar and ffmpeg helpers.
- Input: one video (file path, or a link downloaded with yt-dlp) + a large "Campaign rules" text box.
- Claude reads the transcript against the rules and proposes clips; the user previews them,
  unticks any, then cuts. A feedback box re-picks ("more funny moments").
- Output: one 9:16 mp4 per clip with burned subtitles, saved to
  `<video folder>\WannCuts_output\<name>_clips\`, plus a `clips.csv` (title, start, end, reason).

## Non-goals (this round)
- Sending to Buffer and the embedded Content Rewards panel (later, same section).
- Touching the Edit / Finish / Subtitles / Tools modes or their versions history.

## Anti-goals
- Clips that start/end mid-word or mid-sentence.
- Claude inventing facts about the rules: each clip shows which rules it was checked against.

## Constraints
- Runs on Antoine's Windows PC; Python/Flask app, one page `static/index.html`, ffmpeg via `config.run_ffmpeg`.
- One job at a time (existing `JOB` lock and progress bar are reused).
- Link download via yt-dlp often fails for TikTok/Instagram; a saved file always works. YouTube links usually work.
- Needs the Claude API key (text-only call: transcript + rules, no images, so cheap).

## Approaches considered
1. **Transcript-only picking (chosen).** Reuse `subtitles.transcribe` (word timings, cached, French by default).
   Claude gets the timed transcript + rules and returns clips snapped to phrase boundaries. Cheap, fast, fits
   talking videos (podcasts, streams, interviews) which is what campaign clipping mostly is.
2. Transcript + frames. Better for visual moments but much slower and costlier. Not needed to start.
3. Add as another mode in the Edit row. Rejected by Antoine: Clips must be a completely separate section.

## Design
- **Placement (decided by Antoine):** a separate two-way switch in the header, left of Settings:
  `Editing | Clips`. Choosing Clips hides the Edit/Finish/Subtitles/Tools row and the edit result area and
  shows the Clips page. The choice is remembered like the current mode.
- **Page:** video path/link + Browse; "Campaign rules" textarea (tall); clip count (Auto, 3, 5, 10, 15);
  spoken language (Français default); toggles: vertical 9:16 crop (on), subtitles (on, TikTok style).
  Button "Find clips". Result list: thumbnail, title, start-end and length, Claude's reason, rules check,
  checkbox, small preview player. Below: feedback box + "Re-pick", and "Cut selected clips".
- **Backend:** new `wanncuts/clips.py` (download, pick via `planner.call_claude` with its own tool schema,
  cut/crop/burn) and a few `/api/clips/*` routes in `app.py` (run find, run cut, status via the shared job,
  open folder). Length limits come from the rules text; default 15-60 s if none are stated.
- **State:** clips keep their own small JSON in their output folder; they do not use the edit versions session.

## Left to the builder
Exact tool schema for Claude, snapping logic, 9:16 crop focus (reuse `focus.py` if suitable), UI styling
(match existing orange/grey theme).
