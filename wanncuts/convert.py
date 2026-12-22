"""Photo converter: RAW / HEIC / PNG / WebP / JPEG -> JPEG, PNG or WebP.

RAW files are fully developed with rawpy (the camera's white balance, sRGB, 8 bit). If rawpy is
missing or cannot read a file, the JPEG preview the camera embeds in the RAW is used instead and
the result says so. Originals are never touched: results go in a "Converted" folder beside them.
"""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageOps

from . import config, rawimg

try:  # iPhone HEIC photos
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass

OUT_DIRNAME = "Converted"
FORMATS = {"jpeg": (".jpg", "JPEG"), "png": (".png", "PNG"), "webp": (".webp", "WEBP")}
INPUT_EXT = set(rawimg.RAW_EXT) | set(config.PHOTO_EXT)


def _rawpy():
    try:
        import rawpy  # type: ignore
        return rawpy
    except Exception:
        return None


def list_inputs(path: str) -> list[Path]:
    """The photos to convert: one file, or every photo directly inside a folder."""
    p = Path(path or "")
    if p.is_dir():
        return sorted((f for f in p.iterdir() if f.is_file() and f.suffix.lower() in INPUT_EXT),
                      key=lambda f: f.name.lower())
    if p.is_file():
        if p.suffix.lower() not in INPUT_EXT:
            raise ValueError("That file is not a photo WannCuts can convert.")
        return [p]
    raise ValueError("That folder or photo was not found.")


def develop_raw(path: Path) -> Image.Image:
    """Full development of a RAW file with rawpy. Raises if rawpy is missing or cannot read it."""
    rp = _rawpy()
    if rp is None:
        raise RuntimeError("rawpy is not installed")
    with rp.imread(str(path)) as raw:
        rgb = raw.postprocess(use_camera_wb=True, no_auto_bright=False, output_bps=8)
    return Image.fromarray(rgb)


def _free_name(p: Path) -> Path:
    k, q = 2, p
    while q.exists():
        q = p.with_name(f"{p.stem}_{k}{p.suffix}")
        k += 1
    return q


def _exif_bytes(exif: Image.Exif) -> bytes | None:
    """EXIF to carry over. Orientation is reset to 1 because the pixels are already upright."""
    try:
        exif[0x0112] = 1
        data = exif.tobytes()
        return data or None
    except Exception:
        return None


def _load(src: Path, raw_mode: str, keep_exif: bool, stats: dict) -> tuple[Image.Image, bytes | None, bytes | None]:
    """-> (image, exif bytes or None, icc profile or None). Upright, RGB or RGBA."""
    if rawimg.is_raw(src):
        img = None
        if raw_mode == "full":
            try:
                img = develop_raw(src)
                stats["developed"] += 1
            except Exception:
                img = None
        if img is None:
            img = rawimg.open_image(src)
            if raw_mode == "full":
                stats["fallback"] += 1
        exif = None
        if keep_exif:
            try:
                data, _ = rawimg.preview_bytes(src)
                if data:
                    exif = _exif_bytes(Image.open(io.BytesIO(data)).getexif())
            except Exception:
                exif = None
        return img.convert("RGB"), exif, None
    im = Image.open(src)
    icc = im.info.get("icc_profile")
    exif = _exif_bytes(im.getexif()) if keep_exif else None
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
    else:
        im = im.convert("RGB")
    return im, exif, icc


def convert_one(src: Path, out_dir: Path, fmt: str, quality: int, max_side: int, keep_exif: bool,
                raw_mode: str, stats: dict) -> Path:
    ext, pil_fmt = FORMATS[fmt]
    img, exif, icc = _load(src, raw_mode, keep_exif, stats)
    if max_side and max(img.size) > max_side:
        k = max_side / max(img.size)
        img = img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))), Image.LANCZOS)
    if pil_fmt == "JPEG" and img.mode == "RGBA":      # no transparency in JPEG: put it on white
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.getchannel("A"))
        img = bg
    kw: dict = {}
    if exif:
        kw["exif"] = exif
    if icc:
        kw["icc_profile"] = icc
    if pil_fmt == "JPEG":
        kw.update(quality=quality, optimize=True)
    elif pil_fmt == "WEBP":
        kw.update(quality=quality, method=4)
    else:
        kw.update(compress_level=6)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = _free_name(out_dir / f"{src.stem}{ext}")
    img.save(out, pil_fmt, **kw)
    return out


def convert_files(path: str, fmt: str, quality: int, max_side: int, keep_exif: bool, raw_mode: str,
                  progress) -> dict:
    if fmt not in FORMATS:
        raise ValueError("Pick JPEG, PNG or WebP as the output format.")
    quality = max(1, min(100, int(quality or 92)))
    max_side = max(0, min(20000, int(max_side or 0)))
    raw_mode = "fast" if raw_mode == "fast" else "full"
    files = list_inputs(path)
    if not files:
        raise ValueError("No photos found there. WannCuts converts RAW, HEIC, JPEG, PNG and WebP.")
    p = Path(path)
    out_dir = (p if p.is_dir() else p.parent) / OUT_DIRNAME
    stats = {"developed": 0, "fallback": 0}
    done, failed, outs = 0, [], []
    for i, f in enumerate(files):
        progress(f"Converting {f.name} ({i + 1} of {len(files)})", i / len(files))
        try:
            outs.append(str(convert_one(f, out_dir, fmt, quality, max_side, keep_exif, raw_mode, stats)))
            done += 1
        except Exception as e:
            failed.append({"name": f.name, "error": str(e)[:200]})
    progress("Done", 1.0)
    note = ""
    if stats["fallback"]:
        note = (f"{stats['fallback']} RAW file(s) used the camera's preview JPEG instead of full development "
                "(rawpy is missing or could not read them).")
    return {"done": done, "failed": failed, "out_dir": str(out_dir), "files": outs, "note": note, **stats}
