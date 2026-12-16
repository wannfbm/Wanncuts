# Effects pack (from the two TikTok references) — design

Approved by the user on 2026-12-16 ("do everything you proposed").

## Goal
Bring three effects from the 22 s gym-coach reference video into WannCuts: build-up captions, a name title card, a gym colour look.
## Non-goals
B-roll over the voice (not chosen), red/white colour cards and many text styles from the 44 s video (user: "too much").
## Design
1. **Build-up captions** — new subtitle style `buildup`. Words appear one by one and stay (TAKING / TAKING A / TAKING A STEP), then the line clears at a pause, sentence end, or after 6 words / 28 characters. Small bold white capitals, low and centred. Selectable in Subtitles mode and in Clips.
2. **Name title card** — name (+ optional second line) pops in with a short slide and fade at the start of a video, stays 2.5 s, bold, lower-left third. Added after a video is made (button under the result, works for any result video) and as fields in the Clips section (applied to each clip).
3. **Gym look** — new look `gym` in the look pickers: darker, higher contrast, slightly desaturated, warm orange in highlights.
## Approaches considered
Title card baked into every render graph (3 code paths, high risk) vs one shared after-pass (one extra encode, one code path). Chose the shared after-pass.
