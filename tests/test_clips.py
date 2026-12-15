import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wanncuts import clips  # noqa: E402


def W(t0, t1, text="x"):
    return {"t0": t0, "t1": t1, "text": text}


# a word every 0.5 s from 0 to 100
WORDS = [W(i * 0.5, i * 0.5 + 0.4) for i in range(200)]


def test_default_limits():
    assert clips.parse_length_limits("") == (15.0, 60.0)


def test_limits_range():
    assert clips.parse_length_limits("Clips must be 20-45 seconds long") == (20.0, 45.0)


def test_limits_under():
    assert clips.parse_length_limits("Clips under 30s only") == (15.0, 30.0)


def test_limits_at_least():
    assert clips.parse_length_limits("at least 20 seconds") == (20.0, 60.0)


def test_snap_to_words():
    s, e = clips.snap_clip(10.2, 40.1, WORDS, 100.0, 15, 60)
    assert s == 10.0 and abs(e - 40.4) < 1e-6


def test_snap_rejects_short():
    assert clips.snap_clip(10.0, 15.0, WORDS, 100.0, 15, 60) is None


def test_snap_rejects_long():
    assert clips.snap_clip(0.0, 90.0, WORDS, 100.0, 15, 60) is None


def test_clamp_to_duration():
    r = clips.snap_clip(80.0, 130.0, WORDS, 100.0, 15, 60)
    assert r is not None and r[1] <= 100.0


def test_overlap_keeps_higher_score():
    picks = [{"start": 10, "end": 40, "score": 5}, {"start": 30, "end": 60, "score": 8}]
    out = clips.clean_picks(picks, WORDS, 100.0, 15, 60, None)
    assert len(out) == 1 and out[0]["score"] == 8


def test_sorted_by_start_and_limit():
    picks = [{"start": 60, "end": 90, "score": 9}, {"start": 10, "end": 40, "score": 7},
             {"start": 42, "end": 70, "score": 3}]
    out = clips.clean_picks(picks, WORDS, 100.0, 15, 60, None)
    assert [c["start"] for c in out] == sorted(c["start"] for c in out)
    out2 = clips.clean_picks(picks, WORDS, 100.0, 15, 60, 1)
    assert len(out2) == 1 and out2[0]["score"] == 9


# ---- Task 2: find clips ----
import pytest  # noqa: E402


def _tr(*a, **k):
    return {"words": WORDS, "duration": 100.0, "language": "fr"}


def _patch(monkeypatch, picks=None, tr=_tr):
    from wanncuts import planner, subtitles
    calls = []

    def fake_claude(key, model, content, tool=None, system=None):
        calls.append(content)
        return {"clips": picks if picks is not None else []}
    monkeypatch.setattr(planner, "call_claude", fake_claude)
    monkeypatch.setattr(subtitles, "transcribe", tr)
    return calls


def test_find_clips_snaps_and_numbers(monkeypatch, tmp_path):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    picks = [{"start": 10.2, "end": 40.1, "title": "A", "reason": "r", "rules_check": "ok", "score": 7},
             {"start": 50, "end": 80, "title": "B", "reason": "r", "rules_check": "ok", "score": 9}]
    _patch(monkeypatch, picks)
    r = clips.find_clips(str(v), "Clips 15-60 seconds", None, "fr", "", "key", "m", lambda m, f: None)
    assert [c["id"] for c in r["clips"]] == ["C01", "C02"]
    assert r["clips"][0]["start"] == 10.0 and r["clips"][0]["keep"] is True
    assert r["duration"] == 100.0 and r["words"] == WORDS


def test_find_clips_no_speech_skips_claude(monkeypatch, tmp_path):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")

    def boom(*a, **k):
        raise ValueError("No speech was found in this video.")
    calls = _patch(monkeypatch, [], boom)
    with pytest.raises(ValueError, match="No speech"):
        clips.find_clips(str(v), "", None, "fr", "", "key", "m", lambda m, f: None)
    assert calls == []


def test_find_clips_requires_key(tmp_path):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    with pytest.raises(ValueError, match="API key"):
        clips.find_clips(str(v), "", None, "fr", "", "", "m", lambda m, f: None)


def test_find_clips_empty_rules_and_none_found(monkeypatch, tmp_path):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    _patch(monkeypatch, [])
    with pytest.raises(ValueError, match="No clips"):
        clips.find_clips(str(v), "", None, "fr", "", "key", "m", lambda m, f: None)


def test_find_clips_prompt_carries_rules_and_feedback(monkeypatch, tmp_path):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    calls = _patch(monkeypatch, [{"start": 10, "end": 40, "title": "A", "score": 1}])
    clips.find_clips(str(v), "NO SWEARING", 3, "fr", "more funny", "key", "m", lambda m, f: None)
    text = calls[0][0]["text"]
    assert "NO SWEARING" in text and "more funny" in text and "3" in text


def test_fetch_video_existing_file(tmp_path):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    assert clips.fetch_video(str(v), lambda m, f: None) == str(v)


def test_fetch_video_bad_input():
    with pytest.raises(ValueError, match="save the video"):
        clips.fetch_video("not a file or link", lambda m, f: None)


# ---- Task 3: cut clips ----
def _fake_cut_env(monkeypatch, tmp_path):
    from wanncuts import config, focus, subtitles
    made = []

    def fake_ff(args, what="ffmpeg", timeout=None, cwd=None):
        out = Path(args[-1])
        out.write_bytes(b"v")
        made.append([str(a) for a in args])
    monkeypatch.setattr(config, "run_ffmpeg_checked", fake_ff)
    monkeypatch.setattr(config, "probe", lambda p: {"width": 1920, "height": 1080, "rotation": 0,
                                                     "duration": 100.0, "has_audio": True})
    monkeypatch.setattr(config, "video_enc", lambda w, h: ["-c:v", "libx264"])
    monkeypatch.setattr(focus, "_video_frames", lambda *a, **k: [])
    monkeypatch.setattr(focus, "interest_center", lambda frames: (0.25, 0.5))
    burned = []

    def fake_burn(video, cues, style, progress, out_dir=None, out_name=None):
        out = Path(out_dir) / (out_name + ".mp4")
        out.write_bytes(b"s")
        srt = Path(out_dir) / (out_name + ".srt")
        srt.write_text("x")
        burned.append((video, cues))
        return {"video": str(out), "srt": str(srt), "out_dir": str(out_dir)}
    monkeypatch.setattr(subtitles, "burn", fake_burn)
    return made, burned


def _result(tmp_path):
    v = tmp_path / "talk.mp4"
    v.write_bytes(b"x")
    return {"video": str(v), "duration": 100.0, "words": WORDS, "clips": [
        {"id": "C01", "start": 10.0, "end": 40.4, "title": "First, one", "reason": "r"},
        {"id": "C02", "start": 50.0, "end": 80.4, "title": "Second", "reason": "r"}]}


def test_cut_clips_writes_files_and_csv(monkeypatch, tmp_path):
    made, burned = _fake_cut_env(monkeypatch, tmp_path)
    out = clips.cut_clips(_result(tmp_path), ["C02"], True, True, lambda m, f: None)
    names = [Path(f).name for f in out["files"]]
    assert names == ["talk_C02.mp4"] and Path(out["files"][0]).exists()
    rows = Path(out["csv"]).read_text(encoding="utf-8-sig").splitlines()
    assert rows[0] == "title,start,end,reason" and len(rows) == 2 and rows[1].startswith("Second,")
    assert not list(Path(out["out_dir"]).glob("_tmp*")) and not list(Path(out["out_dir"]).glob("*.srt"))


def test_cut_clips_vertical_crop_follows_subject(monkeypatch, tmp_path):
    made, burned = _fake_cut_env(monkeypatch, tmp_path)
    clips.cut_clips(_result(tmp_path), ["C01"], True, False, lambda m, f: None)
    vf = made[0][made[0].index("-vf") + 1]
    assert "crop=606:1080:" in vf and "scale=1080:1920" in vf


def test_cut_clips_subtitle_times_shifted(monkeypatch, tmp_path):
    made, burned = _fake_cut_env(monkeypatch, tmp_path)
    clips.cut_clips(_result(tmp_path), ["C01"], False, True, lambda m, f: None)
    cues = burned[0][1]
    assert cues and cues[0]["start"] < 1.0 and cues[-1]["start"] < 30.4 and cues[-1]["end"] <= 30.4 + 0.3


def test_cut_clips_nothing_selected(monkeypatch, tmp_path):
    _fake_cut_env(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="Tick at least one"):
        clips.cut_clips(_result(tmp_path), [], True, True, lambda m, f: None)


def test_find_clips_reuses_prior_transcript(monkeypatch, tmp_path):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")

    def boom(*a, **k):
        raise AssertionError("must not transcribe again")
    _patch(monkeypatch, [{"start": 10, "end": 40, "title": "A", "score": 1}], boom)
    r = clips.find_clips(str(v), "", None, "fr", "more funny", "key", "m", lambda m, f: None,
                         prior={"words": WORDS, "duration": 100.0})
    assert len(r["clips"]) == 1


def test_count_is_capped(monkeypatch, tmp_path):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    calls = _patch(monkeypatch, [{"start": 10, "end": 40, "title": "A", "score": 1}])
    clips.find_clips(str(v), "", 500, "fr", "", "key", "m", lambda m, f: None)
    assert f"How many: {clips.MAX_CLIPS}" in calls[0][0]["text"]


def test_prompt_asks_for_viral_picks():
    assert "viral" in clips.SYSTEM.lower()
