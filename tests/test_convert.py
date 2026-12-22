import io
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from wanncuts import convert


def make_jpg(p: Path, size=(400, 300), color=(200, 30, 30), exif=False):
    im = Image.new("RGB", size, color)
    kw = {}
    if exif:
        e = Image.Exif(); e[0x010F] = "TestMaker"; kw["exif"] = e.tobytes()
    im.save(p, "JPEG", **kw)


def test_list_inputs_folder_and_file(tmp_path):
    make_jpg(tmp_path / "a.jpg"); (tmp_path / "b.ARW").write_bytes(b"x"); (tmp_path / "c.txt").write_text("x")
    (tmp_path / "Converted").mkdir(); make_jpg(tmp_path / "Converted" / "old.jpg")
    names = [p.name for p in convert.list_inputs(str(tmp_path))]
    assert names == ["a.jpg", "b.ARW"]
    assert [p.name for p in convert.list_inputs(str(tmp_path / "a.jpg"))] == ["a.jpg"]
    with pytest.raises(ValueError):
        convert.list_inputs(str(tmp_path / "nope"))
    with pytest.raises(ValueError):
        convert.list_inputs(str(tmp_path / "c.txt"))


def test_convert_resize_format_quality(tmp_path):
    make_jpg(tmp_path / "a.jpg", (4000, 3000))
    res = convert.convert_files(str(tmp_path), "webp", 80, 2000, True, "full", lambda m, f: None)
    out = tmp_path / "Converted" / "a.webp"
    assert res["done"] == 1 and out.exists() and res["out_dir"] == str(tmp_path / "Converted")
    assert Image.open(out).size == (2000, 1500)
    res = convert.convert_files(str(tmp_path / "a.jpg"), "png", 90, 0, True, "full", lambda m, f: None)
    assert Image.open(tmp_path / "Converted" / "a.png").size == (4000, 3000)


def test_never_upscales_and_never_overwrites(tmp_path):
    make_jpg(tmp_path / "a.jpg", (400, 300))
    for _ in range(2):
        convert.convert_files(str(tmp_path), "jpeg", 92, 2048, True, "full", lambda m, f: None)
    assert sorted(p.name for p in (tmp_path / "Converted").iterdir()) == ["a.jpg", "a_2.jpg"]
    assert Image.open(tmp_path / "Converted" / "a.jpg").size == (400, 300)


def test_quality_changes_size(tmp_path):
    rng = np.random.default_rng(1)
    Image.fromarray(rng.integers(0, 255, (600, 800, 3), dtype=np.uint8)).save(tmp_path / "n.png")
    convert.convert_files(str(tmp_path / "n.png"), "jpeg", 95, 0, True, "full", lambda m, f: None)
    hi = (tmp_path / "Converted" / "n.jpg").stat().st_size
    convert.convert_files(str(tmp_path / "n.png"), "jpeg", 40, 0, True, "full", lambda m, f: None)
    lo = (tmp_path / "Converted" / "n_2.jpg").stat().st_size
    assert lo < hi


def test_exif_kept_or_dropped(tmp_path):
    make_jpg(tmp_path / "a.jpg", exif=True)
    convert.convert_files(str(tmp_path / "a.jpg"), "jpeg", 90, 0, True, "full", lambda m, f: None)
    convert.convert_files(str(tmp_path / "a.jpg"), "jpeg", 90, 0, False, "full", lambda m, f: None)
    keep = Image.open(tmp_path / "Converted" / "a.jpg").getexif().get(0x010F)
    drop = Image.open(tmp_path / "Converted" / "a_2.jpg").getexif().get(0x010F)
    assert keep == "TestMaker" and drop is None


def test_transparent_png_to_jpeg_goes_on_white(tmp_path):
    Image.new("RGBA", (50, 50), (0, 0, 0, 0)).save(tmp_path / "t.png")
    convert.convert_files(str(tmp_path / "t.png"), "jpeg", 90, 0, True, "full", lambda m, f: None)
    px = Image.open(tmp_path / "Converted" / "t.jpg").getpixel((10, 10))
    assert min(px) > 240


class FakeRaw:
    def __init__(self, arr): self.arr = arr
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def postprocess(self, **kw):
        FakeRaw.kw = kw
        return self.arr


class FakeRawpy:
    @staticmethod
    def imread(path):
        return FakeRaw(np.full((300, 400, 3), 120, dtype=np.uint8))


def test_raw_full_development_uses_rawpy(tmp_path, monkeypatch):
    (tmp_path / "x.ARW").write_bytes(b"raw")
    monkeypatch.setattr(convert, "_rawpy", lambda: FakeRawpy)
    res = convert.convert_files(str(tmp_path), "jpeg", 92, 0, True, "full", lambda m, f: None)
    assert res["done"] == 1 and res["developed"] == 1 and res["fallback"] == 0
    assert FakeRaw.kw["use_camera_wb"] is True and FakeRaw.kw["output_bps"] == 8
    assert Image.open(tmp_path / "Converted" / "x.jpg").size == (400, 300)


def test_raw_falls_back_to_preview_when_rawpy_missing(tmp_path, monkeypatch):
    (tmp_path / "x.ARW").write_bytes(b"raw")
    monkeypatch.setattr(convert, "_rawpy", lambda: None)
    monkeypatch.setattr(convert.rawimg, "open_image", lambda p, draft=None: Image.new("RGB", (200, 100), "gray"))
    res = convert.convert_files(str(tmp_path), "jpeg", 92, 0, True, "full", lambda m, f: None)
    assert res["done"] == 1 and res["fallback"] == 1 and "preview" in res["note"].lower()


def test_raw_fast_mode_skips_rawpy(tmp_path, monkeypatch):
    (tmp_path / "x.ARW").write_bytes(b"raw")
    monkeypatch.setattr(convert, "_rawpy", lambda: (_ for _ in ()).throw(AssertionError("must not be used")))
    monkeypatch.setattr(convert.rawimg, "open_image", lambda p, draft=None: Image.new("RGB", (200, 100), "gray"))
    res = convert.convert_files(str(tmp_path), "jpeg", 92, 0, True, "fast", lambda m, f: None)
    assert res["done"] == 1 and res["fallback"] == 0 and res["developed"] == 0


def test_one_bad_file_does_not_stop_the_batch(tmp_path):
    make_jpg(tmp_path / "a.jpg"); (tmp_path / "b.jpg").write_bytes(b"not an image"); make_jpg(tmp_path / "c.jpg")
    seen = []
    res = convert.convert_files(str(tmp_path), "jpeg", 90, 0, True, "full", lambda m, f: seen.append(f))
    assert res["done"] == 2 and len(res["failed"]) == 1 and res["failed"][0]["name"] == "b.jpg"
    assert seen and seen[-1] == 1.0


def test_empty_folder_is_a_clear_error(tmp_path):
    with pytest.raises(ValueError, match="No photos"):
        convert.convert_files(str(tmp_path), "jpeg", 90, 0, True, "full", lambda m, f: None)
    with pytest.raises(ValueError):
        convert.convert_files(str(tmp_path), "gif", 90, 0, True, "full", lambda m, f: None)
