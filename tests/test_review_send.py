from pathlib import Path

import pytest

from wanncuts import config, review


@pytest.fixture(autouse=True)
def _iso(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "MAP_FILE", tmp_path / "reviews.json")
    monkeypatch.setattr(config, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(review, "site", lambda: ("https://x.test", "k"))


def _info(vcodec="h264", dur=12.0, video=True):
    return {"duration": dur, "has_video": video, "has_audio": True, "vcodec": vcodec, "hdr": False,
            "width": 1080, "height": 1920, "fps": 30.0, "rotation": 0}


def test_playable_as_is_rules(tmp_path):
    f = tmp_path / "a.mp4"; f.write_bytes(b"x" * 100)
    assert review.playable_as_is(f, _info())
    assert not review.playable_as_is(f, _info("hevc"))
    assert not review.playable_as_is(f, _info("prores"))
    mov = tmp_path / "a.mov"; mov.write_bytes(b"x")
    assert not review.playable_as_is(mov, _info())
    big = tmp_path / "b.mp4"; big.write_bytes(b"x")
    assert not review.playable_as_is(big, _info(), max_bytes=0)


def test_send_file_sends_the_original_untouched(tmp_path, monkeypatch):
    f = tmp_path / "final.mp4"; f.write_bytes(b"VIDEO")
    monkeypatch.setattr(config, "probe", lambda p: _info())
    monkeypatch.setattr(review, "fetch", lambda link: {"versions": [{"n": 1}, {"n": 2}]})
    sent = {}
    monkeypatch.setattr(review, "upload", lambda link, n, path, title, label, dur, prog:
                        sent.update(link=link, n=n, path=path, title=title, label=label) or {"url": "https://x.test/review/" + link, "id": link, "n": n})
    monkeypatch.setattr(review, "review_copy", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no re-encode")))
    res = review.send_file(str(f), "Royalty Fitness", lambda m, p: None)
    assert sent["path"] == f and sent["n"] == 3 and sent["title"] == "Royalty Fitness" and sent["label"] == "Version 3"
    assert res["n"] == 3 and res["transcoded"] is False and f.read_bytes() == b"VIDEO"
    # same name -> same link
    assert review.link_id(str(tmp_path), "Royalty Fitness", create=False) == sent["link"]


def test_send_file_first_version_when_site_has_nothing(tmp_path, monkeypatch):
    f = tmp_path / "final.mp4"; f.write_bytes(b"V")
    monkeypatch.setattr(config, "probe", lambda p: _info())
    monkeypatch.setattr(review, "fetch", lambda link: {})
    monkeypatch.setattr(review, "upload", lambda link, n, *a: {"url": "u", "id": link, "n": n})
    assert review.send_file(str(f), "Client", lambda m, p: None)["n"] == 1


def test_send_file_makes_a_streaming_copy_for_hevc_and_cleans_up(tmp_path, monkeypatch):
    f = tmp_path / "final.mov"; f.write_bytes(b"HEVC")
    monkeypatch.setattr(config, "probe", lambda p: _info("hevc"))
    monkeypatch.setattr(review, "fetch", lambda link: {})
    made = {}

    def fake_copy(video, dur, out_dir, progress, force=False):
        made["force"] = force
        p = Path(out_dir) / "_review_copy.mp4"; p.write_bytes(b"H264"); made["p"] = p
        return p
    monkeypatch.setattr(review, "review_copy", fake_copy)
    monkeypatch.setattr(review, "upload", lambda link, n, path, *a: {"url": "u", "id": link, "n": n, "bytes": Path(path).read_bytes()})
    res = review.send_file(str(f), "Client", lambda m, p: None)
    assert made["force"] is True and res["transcoded"] is True and res["bytes"] == b"H264"
    assert not made["p"].exists() and f.read_bytes() == b"HEVC"


def test_send_file_errors(tmp_path, monkeypatch):
    f = tmp_path / "a.mp4"; f.write_bytes(b"x")
    with pytest.raises(ValueError, match="name"):
        review.send_file(str(f), "  ", lambda m, p: None)
    with pytest.raises(ValueError, match="not found"):
        review.send_file(str(tmp_path / "nope.mp4"), "C", lambda m, p: None)
    monkeypatch.setattr(config, "probe", lambda p: _info(video=False))
    with pytest.raises(ValueError, match="video"):
        review.send_file(str(f), "C", lambda m, p: None)


def test_probe_reads_video_codec(tmp_path, monkeypatch):
    import subprocess
    monkeypatch.undo()
    ff = config.ffmpeg_exe()
    v = tmp_path / "h.mp4"
    subprocess.run([ff, "-y", "-f", "lavfi", "-i", "color=c=red:s=160x120:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(v)],
                   capture_output=True, check=True)
    assert config.probe(v)["vcodec"] == "h264"
