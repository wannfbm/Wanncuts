# Photo converter (Tools tab) — design and plan

Approved by the user 2026-12-22 ("je veux le développement complet", rawpy confirmed installed).

**Goal:** convert RAW/HEIC/PNG/WebP/JPEG photos to JPEG, PNG or WebP from the Tools tab. RAW is fully developed with rawpy (fallback: the camera's embedded preview).
**Design:** new `wanncuts/convert.py` (`list_inputs`, `develop_raw`, `convert_one`, `convert_files`); routes `POST /api/convert`, `POST /api/convert/open`, browse kind `photo`; a Tools card with path + Choose folder/photo, format, quality, size, keep photo info, RAW mode. Output goes in `Converted/` beside the originals; originals never touched; name collisions get `_2`.
**Non-goals:** editing/adjusting photos, video conversion, recursive folders.
**Review focus:** rawpy missing or failing on one file (fall back + report, never stop the batch); transparency (PNG/WebP->JPEG on white); huge/odd names; empty folder; same input twice (no overwrite).

### Tasks
1. `convert.py` + tests (`tests/test_convert.py`): listing, resize, quality, exif, alpha->JPEG, raw full/fallback (fake rawpy), collisions, failures isolated, progress.
2. App routes + Tools card + headless UI check; commit; ask before pushing.
