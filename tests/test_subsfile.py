from wanncuts import subsfile


def W(text, start=0.0):
    return [{"t0": start + i, "t1": start + i + 0.8, "text": t} for i, t in enumerate(text.split())]


OLD = W("salut moi c'est eliot je cours souvent le matin avant le travail")
CUES = [{"start": 0.0, "end": 4.0, "text": "Salut, moi c'est Éliot", "marks": {"3": "yellow"}},
        {"start": 4.0, "end": 8.0, "text": "je cours souvent le"},
        {"start": 8.0, "end": 12.0, "text": "matin avant le travail"}]


def test_shifted_video_keeps_corrected_lines():
    out = subsfile.retime(CUES, OLD, W(" ".join(w["text"] for w in OLD), 2.0))
    assert [c["text"] for c in out] == [c["text"] for c in CUES]
    assert [c["start"] for c in out] == [2.0, 6.0, 10.0]
    assert out[0]["marks"] == {"3": "yellow"}


def test_removed_passage_drops_its_line():
    out = subsfile.retime(CUES, OLD, W("salut moi c'est eliot matin avant le travail"))
    assert [c["text"] for c in out] == ["Salut, moi c'est Éliot", "matin avant le travail"]
    assert out[1]["start"] == 4.0


def test_save_and_load(tmp_path):
    f = tmp_path / ("a" + subsfile.SUFFIX)
    subsfile.save(f, CUES, OLD, "tiktok", "fr")
    assert subsfile.load(f)["cues"] == CUES


def test_longer_pause_keeps_a_line_heard_differently():
    w = lambda t, s: {"text": t, "t0": s, "t1": s + 0.3}  # noqa: E731
    old = [w("un", 1.0), w("deux", 1.4), w("blessures", 1.8), w("trois", 2.6), w("quatre", 3.0)]
    new = [w("un", 1.0), w("deux", 1.4), w("blessure", 1.8), w("trois", 4.0), w("quatre", 4.4)]
    cues = [{"start": 1.8, "end": 2.2, "text": "blessures."}]
    assert [(c["start"], c["text"]) for c in subsfile.retime(cues, old, new)] == [(1.8, "blessures.")]


def test_passage_copied_to_the_start_is_captioned_twice():
    w = lambda t, s: {"text": t, "t0": s, "t1": s + 0.3}  # noqa: E731
    words = "un deux trois quatre cinq six ta consultation est gratuite".split()
    old = [w(x, 1.0 + i) for i, x in enumerate(words)]
    new = [w(x, 0.0 + i * 0.5) for i, x in enumerate(words[6:])] + [w(x, 3.0 + i) for i, x in enumerate(words)]
    cues = [{"start": 7.0, "end": 10.3, "text": "ta consultation est gratuite"}]
    got = subsfile.retime(cues, old, new)
    assert [c["text"] for c in got] == ["ta consultation est gratuite"] * 2
    assert got[0]["start"] < 0.1
