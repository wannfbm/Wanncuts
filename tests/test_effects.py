from pathlib import Path

from PIL import Image

from wanncuts import subtitles


def W(t0, t1, text):
    return {"t0": t0, "t1": t1, "text": text}


def test_buildup_accumulates():
    words = [W(0.0, 0.2, "taking"), W(0.25, 0.4, "a"), W(0.45, 0.7, "step"), W(0.75, 1.0, "forward")]
    cues = subtitles.build_cues(words, "buildup")
    assert [c["text"] for c in cues] == ["taking", "taking a", "taking a step", "taking a step forward"]
    assert [c["start"] for c in cues] == [0.0, 0.25, 0.45, 0.75]
    for a, b in zip(cues, cues[1:]):
        assert a["end"] <= b["start"] + 1e-6
    assert all(c["end"] > c["start"] for c in cues)


def test_buildup_resets_on_pause():
    words = [W(0.0, 0.2, "one"), W(0.25, 0.4, "two"), W(1.6, 1.8, "three"), W(1.85, 2.0, "four")]
    texts = [c["text"] for c in subtitles.build_cues(words, "buildup")]
    assert texts == ["one", "one two", "three", "three four"]


def test_buildup_resets_after_sentence_end():
    words = [W(0.0, 0.2, "stop."), W(0.25, 0.4, "go")]
    texts = [c["text"] for c in subtitles.build_cues(words, "buildup")]
    assert texts == ["stop.", "go"]


def test_buildup_max_six_words():
    words = [W(i * 0.3, i * 0.3 + 0.2, w) for i, w in enumerate("a b c d e f g h".split())]
    texts = [c["text"] for c in subtitles.build_cues(words, "buildup")]
    assert texts[5] == "a b c d e f"
    assert texts[6] == "g" and texts[7] == "g h"


def test_buildup_empty_and_punct_only():
    assert subtitles.build_cues([], "buildup") == []
    cues = subtitles.build_cues([W(0, 0.2, "..."), W(0.25, 0.4, "ok")], "buildup")
    assert all(c["text"].strip() for c in cues)


def test_cue_png_buildup_draws_in_lower_half(tmp_path):
    out = tmp_path / "c.png"
    subtitles._cue_png("taking a step", out, 1080, 1920, "buildup")
    im = Image.open(out)
    assert im.size == (1080, 1920)
    box = im.getchannel("A").getbbox()
    assert box and box[1] > 1920 * 0.5
    # smaller than the TikTok style
    out2 = tmp_path / "t.png"
    subtitles._cue_png("taking a step", out2, 1080, 1920, "tiktok")
    b2 = Image.open(out2).getchannel("A").getbbox()
    assert (box[3] - box[1]) < (b2[3] - b2[1])


def test_clips_cut_uses_buildup_style(monkeypatch, tmp_path):
    from wanncuts import clips, config, session
    seen = {}
    monkeypatch.setattr(config, "probe", lambda p: {"width": 1920, "height": 1080, "rotation": 0})
    monkeypatch.setattr(config, "run_ffmpeg_checked", lambda *a, **k: None)
    monkeypatch.setattr(session, "output_root", lambda p: tmp_path)
    monkeypatch.setattr(clips.focus if hasattr(clips, "focus") else __import__("wanncuts.focus", fromlist=["x"]),
                        "interest_center", lambda f: (0.5, 0.5), raising=False)
    monkeypatch.setattr("wanncuts.focus._video_frames", lambda *a, **k: [], raising=False)

    def fake_burn(video, cues, style, progress, out_dir=None, out_name=None):
        seen["style"], seen["texts"] = style, [c["text"] for c in cues]
        (tmp_path / f"{out_name}.srt").write_text("x")
        return {"srt": str(tmp_path / f"{out_name}.srt")}
    monkeypatch.setattr(subtitles, "burn", fake_burn)
    src = tmp_path / "v.mp4"; src.write_bytes(b"x")
    result = {"video": str(src), "clips": [{"id": "C1", "start": 0.0, "end": 2.0, "title": "t"}],
              "words": [W(0.1, 0.3, "hello"), W(0.35, 0.6, "world")]}
    clips.cut_clips(result, ["C1"], True, True, lambda m, f: None, "buildup")
    assert seen["style"] == "buildup" and seen["texts"] == ["hello", "hello world"]


def test_gym_look_in_both_lists():
    from wanncuts import planner, render
    assert "gym" in planner.LOOKS and "gym" in render.LOOKS


def test_gym_look_runs_in_ffmpeg(tmp_path):
    import subprocess
    from wanncuts import config, render
    vf = ",".join(render.LOOKS["gym"])
    out = tmp_path / "g.png"
    r = subprocess.run([config.ffmpeg_exe(), "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:d=1", "-vf", vf,
                        "-frames:v", "1", str(out)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode()[-400:]
    base = tmp_path / "b.png"
    subprocess.run([config.ffmpeg_exe(), "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:d=1", "-frames:v", "1", str(base)],
                   capture_output=True, check=True)
    from PIL import Image, ImageStat
    lum = lambda p: sum(ImageStat.Stat(Image.open(p).convert("L")).mean)  # noqa: E731
    assert lum(out) < lum(base)    # darker than the original
