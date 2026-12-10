"""Open camera RAW files fast by reading the JPEG preview the camera embeds in them.

Most RAW formats (Sony ARW, Nikon NEF, Canon CR2, DNG, Olympus ORF, Panasonic
RW2, Pentax PEF) are TIFF containers holding a full-size or large JPEG preview.
We walk the TIFF directories and take the biggest JPEG. That is roughly 50x
faster than developing the raw and plenty for culling and social-media edits.
rawpy is used as a fallback for formats that are not TIFF-based (CR3, RAF).
"""
from __future__ import annotations

import datetime as dt
import io
import struct
from pathlib import Path

from PIL import Image, ImageOps

RAW_EXT = {".arw", ".srf", ".sr2", ".nef", ".nrw", ".cr2", ".cr3", ".dng", ".orf", ".rw2", ".pef",
           ".raf", ".raw", ".rwl", ".srw", ".3fr", ".iiq", ".erf", ".kdc", ".mrw", ".x3f"}

_ROTATE = {3: Image.ROTATE_180, 6: Image.ROTATE_270, 8: Image.ROTATE_90}
_FLIP = {2: Image.FLIP_LEFT_RIGHT, 4: Image.FLIP_TOP_BOTTOM, 5: Image.TRANSPOSE, 7: Image.TRANSVERSE}


def is_raw(path: str | Path) -> bool:
    return Path(path).suffix.lower() in RAW_EXT


def _read_head(path: str | Path, n: int = 4 << 20) -> bytes:
    with open(path, "rb") as f:
        return f.read(n)


def _tiff_scan(path: str | Path) -> dict:
    """Return {'jpegs': [(offset, length)], 'orientation': int, 'time': float|None}."""
    out = {"jpegs": [], "orientation": 1, "time": None, "subsec": 0.0}
    with open(path, "rb") as f:
        head = f.read(8)
        if head[:2] == b"II":
            end = "<"
        elif head[:2] == b"MM":
            end = ">"
        else:
            return out
        if struct.unpack(end + "H", head[2:4])[0] not in (42, 0x4F52, 0x5352, 0x55):  # TIFF, ORF, RW2
            return out

        def rd(off: int, n: int) -> bytes:
            f.seek(off)
            return f.read(n)

        def u16(off):
            return struct.unpack(end + "H", rd(off, 2))[0]

        def u32(off):
            return struct.unpack(end + "I", rd(off, 4))[0]

        seen: set[int] = set()

        def walk(off: int, depth: int = 0, is_exif: bool = False):
            if not off or off in seen or depth > 4 or len(seen) > 40:
                return 0
            seen.add(off)
            try:
                n = u16(off)
            except struct.error:
                return 0
            if n > 600:
                return 0
            raw = rd(off + 2, 12 * n + 4)
            tags = {}
            for i in range(n):
                t, ty, c = struct.unpack(end + "HHI", raw[12 * i:12 * i + 8])
                vb = raw[12 * i + 8:12 * i + 12]
                if ty == 3 and c == 1:
                    v = struct.unpack(end + "H", vb[:2])[0]
                else:
                    v = struct.unpack(end + "I", vb)[0]
                tags[t] = (ty, c, v)
            if 0x201 in tags and 0x202 in tags:
                out["jpegs"].append((tags[0x201][2], tags[0x202][2]))
            comp = tags.get(0x103, (0, 0, 0))[2]
            if comp in (6, 7) and 0x111 in tags and 0x117 in tags and tags[0x111][1] == 1:
                # a single-strip JPEG (lossy previews; lossless raw data is filtered by the SOI check)
                out["jpegs"].append((tags[0x111][2], tags[0x117][2]))
            if depth == 0 and 0x112 in tags and not is_exif:
                if out["orientation"] == 1:
                    out["orientation"] = tags[0x112][2] or 1
            if is_exif:
                for tag in (0x9003, 0x9004):
                    if tag in tags and out["time"] is None:
                        ty, c, v = tags[tag]
                        try:
                            s = rd(v, min(c, 32)).split(b"\0")[0].decode("ascii", "ignore").strip()
                            out["time"] = dt.datetime.strptime(s[:19], "%Y:%m:%d %H:%M:%S").timestamp()
                        except Exception:
                            pass
                if 0x9291 in tags:
                    ty, c, v = tags[0x9291]
                    try:
                        sb = (struct.pack(end + "I", v) if c <= 4 else rd(v, c)).split(b"\0")[0]
                        out["subsec"] = float("0." + sb.decode("ascii", "ignore").strip()) if sb.strip() else 0.0
                    except Exception:
                        pass
            if 0x14A in tags:
                ty, c, v = tags[0x14A]
                subs = [v] if c == 1 else [u32(v + 4 * i) for i in range(min(c, 8))]
                for s in subs:
                    walk(s, depth + 1)
            if 0x8769 in tags:
                walk(tags[0x8769][2], depth + 1, is_exif=True)
            return struct.unpack(end + "I", raw[12 * n:12 * n + 4])[0] if len(raw) >= 12 * n + 4 else 0

        nxt = struct.unpack(end + "I", head[4:8])[0]
        chain = 0
        while nxt and chain < 8:
            nxt = walk(nxt)
            chain += 1

        good = []
        size = f.seek(0, 2)
        for off, ln in out["jpegs"]:
            if ln > 2000 and off + ln <= size and rd(off, 2) == b"\xff\xd8":
                good.append((off, ln))
        out["jpegs"] = sorted(set(good), key=lambda x: -x[1])
    if out["time"] is not None:
        out["time"] += out["subsec"]
    return out


def raw_info(path: str | Path) -> dict:
    try:
        return _tiff_scan(path)
    except Exception:
        return {"jpegs": [], "orientation": 1, "time": None}


def preview_bytes(path: str | Path) -> tuple[bytes | None, int]:
    """Largest embedded JPEG and the orientation it must be displayed with."""
    info = raw_info(path)
    with open(path, "rb") as f:
        for off, ln in info["jpegs"]:
            f.seek(off)
            head = f.read(4)
            if head[2:4] == b"\xff\xc3":  # lossless JPEG = the raw sensor data, not a preview
                continue
            f.seek(off)
            data = f.read(ln)
            try:
                Image.open(io.BytesIO(data)).size
            except Exception:
                continue
            return data, info["orientation"]
    try:
        import rawpy  # type: ignore

        with rawpy.imread(str(path)) as r:
            th = r.extract_thumb()
            if th.format == rawpy.ThumbFormat.JPEG:
                return bytes(th.data), 1  # rawpy thumbs from CR3/RAF are usually already upright-tagged
    except Exception:
        pass
    return None, 1


def open_image(path: str | Path, draft: tuple[int, int] | None = None) -> Image.Image:
    """Open any supported photo (JPEG/PNG/HEIC/RAW) upright, as RGB."""
    if is_raw(path):
        data, orient = preview_bytes(path)
        if not data:
            raise ValueError(f"No preview could be read from {Path(path).name}")
        img = Image.open(io.BytesIO(data))
        if draft:
            try:
                img.draft("RGB", draft)
            except Exception:
                pass
        had_exif_orient = img.getexif().get(0x0112, 1) not in (None, 1)
        img = ImageOps.exif_transpose(img).convert("RGB")
        if not had_exif_orient:
            if orient in _ROTATE:
                img = img.transpose(_ROTATE[orient])
            elif orient in _FLIP:
                img = img.transpose(_FLIP[orient])
        return img
    img = Image.open(path)
    if draft:
        try:
            img.draft("RGB", draft)
        except Exception:
            pass
    return ImageOps.exif_transpose(img).convert("RGB")


def capture_time(path: str | Path) -> float | None:
    return raw_info(path).get("time") if is_raw(path) else None


def preview_size(path: str | Path) -> tuple[int, int]:
    data, _ = preview_bytes(path)
    if not data:
        return (0, 0)
    return Image.open(io.BytesIO(data)).size
