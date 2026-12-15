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
