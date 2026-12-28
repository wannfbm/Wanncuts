WannCuts
=======

Cull a folder of photos and videos, describe the edit in a prompt, get a
finished vertical video plus a timeline you can open in DaVinci Resolve.

Start
-----
1. Install Python 3.11+ from https://www.python.org/downloads/ if you don't
   have it (tick "Add python.exe to PATH").
2. Double-click run.bat. The first run installs what it needs (a few minutes),
   then WannCuts opens in your browser. Keep the black window open while you
   use it; close it to quit.
3. Settings (top right): paste your Claude API key from console.anthropic.com.
   Without a key the app still works, but it only matches keywords in your
   prompt and cannot look at your shots.

Use
---
1. Pick the folder and click "Find the best shots". Everything is scored on
   your PC. Click any shot to keep or remove it.
2. Write the prompt. Optional: a reference video (file or link) to copy the
   pacing from, and a music file to cut to the beat.
3. "Make the edit". Then use "Re-edit" with plain-language feedback.

Finish a video you already edited (step 4)
------------------------------------------
Load a video that is already cut and write what it needs. WannCuts finds the
cuts and can add a color look, vignette, grain, flashes on cuts, shakes,
zooms, short text, music and a new format (for example 9:16 from a 16:9
video). It cannot re-order or trim shots. You get <name>_finished.mp4 next
to the original, and a box to write changes.

Subtitles (step 5)
------------------
Pick an edit made here or any finished video, choose the spoken language
(French by default) and a style, click Transcribe, fix any misheard words,
then "Add subtitles to the video". You get <name>_subtitled.mp4 and an .srt
file next to the original; the original is not changed.
The first use downloads the speech model (about 0.5 GB, or 1.5 GB for
"Better"). After that it works offline and nothing is sent anywhere.
Edits made here are silent unless you set "Sound of the video clips" to
"Keep original sound" (real-time shots keep their sound) or add music.

Put your subtitles back after another edit (CapCut...)
Each subtitled version has a .wcsubs.json file in its folder (press "Apply
changes" once on an older version to create it). Edit and export the video
WITHOUT subtitles, then in Subtitles choose the new video, add that file under
"Saved subtitles" and click "Make subtitles". Lines of removed passages are
dropped; added passages are not subtitled; check the lines if you reorder.

Clips (a section of its own)
----------------------------
Click "Clips" at the top right (next to Settings); "Editing" takes you back.
Pick a long video (a file, or a link: YouTube works best, TikTok and Instagram
often block downloads) and paste the campaign rules. "Find clips" listens to the
video on your PC, then sends only the text of what was said and your rules to
Claude (needs the API key), which picks the moments that fit: each one starts and
ends on a full phrase and shows why it was picked and which rules it meets.
Tick the ones you want, preview them, then "Cut the ticked clips": each is cropped
to 9:16 around the speaker, with TikTok-style subtitles, saved to
<video folder>\WannCuts_output\<video name>_clips\ with a clips.csv.
"Pick again" takes a change ("more funny moments") without listening again.
Clip length comes from the rules ("20-45 seconds"); without it, 15 to 60 seconds.

Output
------
Each edit is saved in <your folder>\WannCuts_output\<date_time>\
  edit.mp4 / edit_no_music.mp4   the finished video
  clips\                         every shot as its own clip
  timeline_for_resolve.fcpxml    Resolve: File > Import > Timeline
  shot_list.csv                  which source file and timecode each shot uses
  plan.json                      the full edit plan

Good to know
------------
- Your photos and videos never leave the PC. Only small thumbnails of the
  kept shots are sent to Claude when you make an edit.
- The API key is saved in config.json next to this file.
- Original clip sound is off by default; turn it on in step 2 if people talk in your clips.
- The Resolve timeline points at the rendered shot clips (effects baked in),
  so you can reorder, trim, swap and regrade, but not undo a speed change.
- Link download for reference videos uses yt-dlp and often fails on TikTok
  and Instagram. Saving the video and picking the file always works.
- Camera RAW photos (Sony ARW, Nikon NEF, Canon CR2, DNG...) are read through
  the preview the camera embeds in them. Camera card folders work as-is.
- Slow motion is only applied to clips shot at 50 fps or more.

Fonts: Anton (SIL Open Font License, see fonts/OFL.txt).
