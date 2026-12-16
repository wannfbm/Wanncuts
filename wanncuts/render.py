"""Render an edit plan with ffmpeg.

Every shot is rendered to its own clip (frame-exact, same codec settings), the
clips are joined without re-encoding, and music is added last. The per-shot
clips are also what the Resolve timeline points at.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from . import config, fcpxml, planner, rawimg
from .planner import _font

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except Exception:  # pragma: no cover
    pass

class _Enc(list):
    """Encoder arguments for shot clips, decided when used (so the Settings choice applies right away)."""
    def _now(self):
        return config.video_enc(1080, 1920) + [
            "-r", str(config.FPS), "-g", str(config.FPS), "-video_track_timescale", "30000", "-an"]

    def __iter__(self):
        return iter(self._now())

    def __len__(self):
        return len(self._now())

    def __radd__(self, other):
        return list(other) + self._now()

    def __add__(self, other):
        return self._now() + list(other)


ENC = _Enc()

LOOKS = {
    "natural": ["eq=contrast=1.04:saturation=1.06"],
    "punchy": ["eq=contrast=1.13:saturation=1.28", "unsharp=5:5:0.5"],
    "cinematic": ["eq=contrast=1.08:saturation=0.92",
                  "colorbalance=rs=-0.05:bs=0.07:rh=0.05:bh=-0.06"],
    "warm": ["colorbalance=rm=0.06:bm=-0.06:rh=0.03:bh=-0.04", "eq=saturation=1.08:contrast=1.04"],
    "cool": ["colorbalance=rm=-0.05:bm=0.06:bh=0.03", "eq=saturation=1.02:contrast=1.06"],
    "moody": ["eq=contrast=1.16:saturation=0.8:brightness=-0.03",
              "curves=all='0/0 0.12/0.06 0.5/0.48 1/0.96'"],
    "bw": ["hue=s=0", "eq=contrast=1.16"],
    # dark, contrasty, a little desaturated, warm orange in the highlights (gym / coach videos)
    "gym": ["eq=contrast=1.18:saturation=0.9:brightness=-0.04:gamma=0.94",
            "colorbalance=rs=0.02:bs=-0.03:rm=0.03:bm=-0.04:rh=0.10:gh=0.03:bh=-0.10",
            "curves=all='0/0 0.15/0.09 0.5/0.46 1/0.97'"],
}


def _even(v: float) -> int:
    return int(math.ceil(v / 2.0) * 2)


def prep_photo(path: str, cache: Path, cover_w: int, cover_h: int) -> Path:
    """Upright, right-sized JPEG copy of a photo (handles EXIF rotation and HEIC)."""
    st = os.stat(path)
    key = hashlib.sha1(f"{path}|{st.st_size}|{int(st.st_mtime)}|{cover_w}x{cover_h}".encode("utf-8")).hexdigest()[:16]
    out = cache / f"photo_{key}.jpg"
    if out.exists():
        return out
    if True:
        img = rawimg.open_image(path)
        scale = max(cover_w / img.width, cover_h / img.height)
        if scale < 1.0:
            img = img.resize((max(2, round(img.width * scale)), max(2, round(img.height * scale))), Image.LANCZOS)
        img.save(out, "JPEG", quality=93)
    return out


def text_png(text: str, w: int, h: int, pos: str, out: Path, scale: float = 1.0) -> Path:
    """Big bold caption as a transparent full-frame PNG."""
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    text = text.upper()
    size = int(w * 0.115 * scale)
    font = _font(size)
    d = ImageDraw.Draw(img)

    def wrap(fnt):
        lines, cur = [], ""
        for word in text.split():
            trial = (cur + " " + word).strip()
            if d.textlength(trial, font=fnt) <= w * 0.86 or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        if cur:
            lines.append(cur)
        return lines

    lines = wrap(font)
    while (len(lines) > 3 or any(d.textlength(l, font=font) > w * 0.9 for l in lines)) and size > 28:
        size = int(size * 0.88)
        font = _font(size)
        lines = wrap(font)
    lh = int(size * 1.12)
    total = lh * len(lines)
    cy = {"top": h * 0.16, "center": h * 0.5, "bottom": h * 0.70}.get(pos, h * 0.70)
    y0 = int(cy - total / 2)
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ds = ImageDraw.Draw(shadow)
    for k, line in enumerate(lines):
        x = (w - d.textlength(line, font=font)) / 2
        ds.text((x, y0 + k * lh + size * 0.05), line, font=font, fill=(0, 0, 0, 200))
    shadow = shadow.filter(ImageFilter.GaussianBlur(size * 0.09))
    img = Image.alpha_composite(img, shadow)
    d = ImageDraw.Draw(img)
    for k, line in enumerate(lines):
        x = (w - d.textlength(line, font=font)) / 2
        d.text((x, y0 + k * lh), line, font=font, fill=(255, 255, 255, 255),
               stroke_width=max(2, size // 22), stroke_fill=(0, 0, 0, 255))
    img.save(out, "PNG")
    return out


def _hdr_chain() -> list[str]:
    if "zscale" in config.ffmpeg_filters() and "tonemap" in config.ffmpeg_filters():
        return ["zscale=t=linear:npl=100", "format=gbrpf32le", "zscale=p=bt709",
                "tonemap=tonemap=hable:desat=0", "zscale=t=bt709:m=bt709:r=tv", "format=yuv420p"]
    return []


def _geometry(w: int, h: int, framing: str, center: tuple = (0.5, 0.5)) -> str:
    """Fill the frame: crop around the subject (center = where it is, 0..1), or keep the whole image
    over a blurred copy of itself."""
    cx, cy = (c if isinstance(c, str) else f"{c:.3f}" for c in center)   # numbers, or expressions of t
    cover = (f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=bicubic,"
             f"crop={w}:{h}:x='max(0,min(iw-ow,iw*({cx})-ow/2))':y='max(0,min(ih-oh,ih*({cy})-oh/2))'")
    if framing != "blur":
        return f"[g0]{cover},setsar=1[g1]"
    return (f"[g0]split[bg0][fg0];"
            f"[bg0]scale={_even(w / 4)}:{_even(h / 4)}:force_original_aspect_ratio=increase,"
            f"crop={_even(w / 4)}:{_even(h / 4)},gblur=sigma=12,scale={w}:{h},eq=brightness=-0.08[bg1];"
            f"[fg0]scale={w}:{h}:force_original_aspect_ratio=decrease:flags=bicubic[fg1];"
            f"[bg1][fg1]overlay=(W-w)/2:(H-h)/2,setsar=1[g1]")


def _motion(motion: str, n: int, w: int, h: int) -> str | None:
    nn = max(1, n - 1)
    amt = 0.12
    z, px, py = None, "0.5", "0.5"
    if motion == "zoom_in":
        z = f"1+{amt}*on/{nn}"
    elif motion == "zoom_out":
        z = f"1+{amt}-{amt}*on/{nn}"
    elif motion == "punch_in":
        z = "1+0.16*min(1,on/4)"
    elif motion == "push":   # fixed tighter framing (hides jump cuts in talking videos)
        z = "1.15"
        py = "0.4"
    elif motion in ("pan_left", "pan_right", "pan_up", "pan_down"):
        z = "1.14"
        ramp = f"on/{nn}"
        if motion == "pan_right":
            px = ramp
        elif motion == "pan_left":
            px = f"1-{ramp}"
        elif motion == "pan_down":
            py = ramp
        else:
            py = f"1-{ramp}"
    if z is None:
        return None
    return (f"zoompan=z='{z}':x='(iw-iw/zoom)*({px})':y='(ih-ih/zoom)*({py})'"
            f":d=1:s={w}x{h}:fps={config.FPS}")


def _needs_blur(shot_w: int, shot_h: int, w: int, h: int) -> bool:
    if not shot_w or not shot_h:
        return False
    src, dst = shot_w / shot_h, w / h
    kept = min(src, dst) / max(src, dst)  # share of the picture a centre-crop keeps
    return kept < 0.6


def _leak_png(cache: Path, w: int, h: int, side: str) -> Path:
    """Warm light-leak overlay: an orange/amber glow from one side, transparent elsewhere."""
    p = cache / f"leak_{side}_{w}x{h}.png"
    if p.exists():
        return p
    import numpy as np
    from PIL import Image
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx = -0.1 * w if side == "left" else 1.1 * w
    d = np.sqrt(((xx - cx) / (0.9 * w)) ** 2 + ((yy - 0.35 * h) / (0.8 * h)) ** 2)
    a = np.clip(1.15 - d, 0, 1) ** 1.6
    img = np.zeros((h, w, 4), np.float32)
    img[..., 0], img[..., 1], img[..., 2] = 255, 140 + 70 * a, 40 + 40 * a
    img[..., 3] = 255 * np.clip(a * 1.1, 0, 1)
    Image.fromarray(img.astype(np.uint8), "RGBA").save(p)
    return p


def _tr_windows(shot: dict, dur: float) -> tuple[str | None, str | None, float]:
    """(incoming transition, outgoing transition, window length) for the animated transitions."""
    anim = ("whip_left", "whip_right", "zoom_blur", "blur", "light_leak")
    tin = shot.get("transition") if shot.get("transition") in anim else None
    tout = shot.get("next_transition") if shot.get("next_transition") in anim else None
    return tin, tout, min(0.22, dur / 3)


def _p_in(d: float) -> str:   # 1 at the start of the shot -> 0 after d seconds
    return f"max(0,1-t/{d:.4f})"


def _p_out(dur: float, d: float) -> str:   # 0 until dur-d -> 1 at the end
    return f"max(0,min(1,(t-{dur - d:.4f})/{d:.4f}))"


def _win(tin, tout, dur: float, d: float, names: tuple) -> str | None:
    parts = []
    if tin in names:
        parts.append(f"lt(t,{d:.4f})")
    if tout in names:
        parts.append(f"gt(t,{dur - d:.4f})")
    return "+".join(parts) or None


def render_shot(shot: dict, out: Path, w: int, h: int, look: str, vignette: bool, grain: bool,
                framing: str, cache: Path, dims: dict, fade_in: bool = True) -> Path:
    fps = config.FPS
    n = int(shot["frames"])
    dur = n / fps
    is_photo = shot["kind"] == "photo"
    motion = shot.get("motion") or "none"
    ss = 2.0 if is_photo else 1.5
    has_move = _motion(motion, n, w, h) is not None
    gw, gh = (_even(w * ss), _even(h * ss)) if has_move else (w, h)

    inputs: list[str] = []
    pre: list[str] = []
    if is_photo:
        src = prep_photo(shot["path"], cache, _even(w * 2), _even(h * 2))
        inputs += ["-loop", "1", "-framerate", str(fps), "-t", f"{dur + 0.5:.3f}", "-i", str(src)]
        head = "[0:v]" + f"fps={fps}"
    else:
        speed = float(shot.get("speed") or 1.0)
        ramp = shot.get("ramp") or "none"
        if ramp != "none":
            floor = float(shot.get("min_speed") or 1.0)  # slowest this clip's frame rate allows
            fast, slow = speed * 2.0, max(floor, speed * 0.5)
            s1, s2 = (fast, slow) if ramp == "fast_to_slow" else (slow, fast)
            need1, need2 = dur / 2 * s1, dur / 2 * s2
            need = need1 + need2
        else:
            need = dur * speed
        inputs += ["-ss", f"{shot.get('src_in', 0.0):.3f}", "-t", f"{need + 0.6:.3f}", "-i", shot["path"]]
        hdr = ",".join(_hdr_chain()) if shot.get("hdr") else ""
        base = "[0:v]" + (hdr + "," if hdr else "") + "setpts=PTS-STARTPTS"
        if ramp != "none":
            head = (f"{base},split[r0][r1];"
                    f"[r0]trim=0:{need1:.4f},setpts=(PTS-STARTPTS)/{s1:.4f}[r2];"
                    f"[r1]trim={need1:.4f}:{need:.4f},setpts=(PTS-STARTPTS)/{s2:.4f}[r3];"
                    f"[r2][r3]concat=n=2:v=1:a=0,fps={fps}")
        else:
            head = f"{base},setpts=PTS/{speed:.4f},fps={fps}"
    k = float(shot.get("_k") or 1.0)
    if shot.get("effect") == "freeze" and not is_photo:
        fz = max(2, int(n * 0.55))
        head += f",trim=end_frame={fz},setpts=PTS-STARTPTS"
    graph = [head + ",tpad=stop_mode=clone:stop_duration=4[g0]"]

    sw, sh = dims.get(shot["id"], (0, 0))
    use_blur = framing == "blur" and _needs_blur(sw, sh, w, h)
    center = (0.5, 0.5)
    if not use_blur and sw and sh and abs((sw / sh) - (w / h)) / (w / h) > 0.15:   # a real crop: follow the subject
        from . import focus
        center = focus.shot_center(shot, cache)
    graph.append(_geometry(gw, gh, "blur" if use_blur else "crop", center))

    chain: list[str] = []
    mv = _motion(motion, n, w, h)
    if mv:
        chain.append(mv)
    if shot.get("effect") == "shake":   # soft, low-frequency shake; amplitude follows the strength
        a = 0.012 * k + 0.004
        chain.append(f"crop=iw/{1 + 2 * a:.4f}:ih/{1 + 2 * a:.4f}"
                     f":x='(iw-ow)/2+((iw-ow)/2)*(0.7*sin(n*0.83)+0.3*sin(n*2.1))'"
                     f":y='(ih-oh)/2+((ih-oh)/2)*(0.7*cos(n*0.97)+0.3*sin(n*1.7))'")
        chain.append(f"scale={w}:{h}")
    tin, tout, td = _tr_windows(shot, dur) if fade_in else (None, None, 0.2)
    whips = ("whip_left", "whip_right")
    if tin in whips or tout in whips:
        def wd(x):
            return 1 if x == "whip_left" else -1
        terms = []
        if tin in whips:   # comes in from the side opposite to the whip direction
            terms.append(f"-({wd(tin)})*pow({_p_in(td)},2)")
        if tout in whips:
            terms.append(f"({wd(tout)})*pow({_p_out(dur, td)},2)")
        sc = 1 + 0.35 * k
        chain.append(f"scale={_even(w * sc)}:{_even(h * sc)}")
        chain.append(f"crop={w}:{h}:x='(iw-ow)/2+(iw-ow)/2*({'+'.join(terms)})':y='(ih-oh)/2'")
        en = _win(tin, tout, dur, td, whips)
        chain.append(f"avgblur=sizeX={max(3, int(36 * k * w / 1080))}:sizeY=1:enable='{en}'")
    if tin == "zoom_blur" or tout == "zoom_blur":
        terms = []
        if tin == "zoom_blur":
            terms.append(f"pow({_p_in(td)},2)")
        if tout == "zoom_blur":
            terms.append(f"pow({_p_out(dur, td)},2)")
        z = f"(1+{0.55 * k:.3f}*({'+'.join(terms)}))"
        chain.append(f"scale=w='trunc({w}*{z}/2)*2':h='trunc({h}*{z}/2)*2':eval=frame")
        chain.append(f"crop={w}:{h}:x='(iw-ow)/2':y='(ih-oh)/2'")
        chain.append(f"gblur=sigma={6 * k * w / 1080:.2f}:enable='{_win(tin, tout, dur, td, ('zoom_blur',))}'")
    if tin == "blur" or tout == "blur":
        en1 = _win(tin, tout, dur, td, ("blur",))
        en2 = _win(tin, tout, dur, td * 0.5, ("blur",))
        chain.append(f"gblur=sigma={7 * k * w / 1080:.2f}:enable='{en1}'")
        chain.append(f"gblur=sigma={10 * k * w / 1080:.2f}:enable='{en2}'")
    # gentle exposure match toward a common midpoint, then the look
    luma = min(0.9, max(0.05, float(shot.get("luma") or 0.45)))
    g = math.log(luma) / math.log(0.46)
    g = 1.0 + 0.5 * (min(1.35, max(0.8, g)) - 1.0)
    if abs(g - 1.0) > 0.02:
        chain.append(f"eq=gamma={g:.3f}")
    chain += LOOKS.get(look, LOOKS["natural"])
    chain += planner.color_filters(shot.get("color"))
    if shot.get("effect") == "rgb_split":
        px = max(3, int(12 * k))
        chain.append(f"rgbashift=rh=-{px}:bh={px}:enable='lt(t,0.35)'")
    if shot.get("effect") == "glitch":
        px = max(4, int(16 * k))
        g = "lt(mod(n,9),2)*lt(t,0.75)"
        chain.append(f"rgbashift=rh=-{px}:gv={px // 2}:bh={px}:enable='{g}'")
        chain.append(f"noise=alls={int(25 * k)}:allf=t:enable='{g}'")
    if shot.get("effect") == "freeze" and not is_photo:
        tf = max(2, int(n * 0.55)) / fps
        chain.append(f"eq=brightness={0.18 * k:.3f}:enable='between(t,{tf:.3f},{tf + 0.08:.3f})'")
    if vignette:
        chain.append("vignette=PI/5")
    if grain:
        chain.append("noise=alls=5:allf=t")
    chain.append("format=yuv420p")
    graph.append("[g1]" + ",".join(chain) + "[c0]")
    last = "c0"
    leak_n = 0
    for which, on in (("in", tin == "light_leak"), ("out", tout == "light_leak")):
        if not on:
            continue
        idx = 1 + leak_n + (0)
        png = _leak_png(cache, w, h, "left" if which == "in" else "right")
        inputs += ["-loop", "1", "-framerate", str(fps), "-t", f"{dur + 0.5:.3f}", "-i", str(png)]
        a = min(1.0, 0.55 + 0.3 * k)
        d2 = td * 1.4
        if which == "in":
            alpha = f"colorchannelmixer=aa={a:.2f},fade=t=out:st=0:d={d2:.3f}:alpha=1"
        else:
            alpha = f"colorchannelmixer=aa={a:.2f},fade=t=in:st={max(0.0, dur - d2):.3f}:d={d2:.3f}:alpha=1"
        graph.append(f"[{idx}:v]format=rgba,{alpha}[lk{leak_n}];[{last}][lk{leak_n}]overlay=0:0:format=auto[lo{leak_n}]")
        last = f"lo{leak_n}"
        leak_n += 1

    if shot.get("text"):
        png = text_png(shot["text"], w, h, shot.get("text_position", "bottom"),
                       cache / f"text_{hashlib.sha1((shot['text'] + shot.get('text_position', '') + str((w, h))).encode()).hexdigest()[:12]}.png",
                       scale=shot.get("text_scale", 1.0))
        inputs += ["-loop", "1", "-framerate", str(fps), "-i", str(png)]
        graph.append(f"[{1 + leak_n}:v]format=rgba,fade=t=in:st=0:d=0.12:alpha=1[t0];[{last}][t0]overlay=0:0:format=auto[c1]")
        last = "c1"

    tail: list[str] = []
    if fade_in:
        tr = shot.get("transition", "cut")
        if tr == "flash":
            tail.append(f"fade=t=in:st=0:d={min(0.22, dur / 2):.3f}:color=white")
        elif tr == "dip_black":
            tail.append(f"fade=t=in:st=0:d={min(0.3, dur / 2):.3f}")
        if shot.get("next_transition") == "dip_black":
            d = min(0.3, dur / 2)
            tail.append(f"fade=t=out:st={dur - d:.3f}:d={d:.3f}")
        elif shot.get("next_transition") == "end":
            d = min(0.35, dur / 2)
            tail.append(f"fade=t=out:st={dur - d:.3f}:d={d:.3f}")
    tail.append("format=yuv420p")
    graph.append(f"[{last}]" + ",".join(tail) + "[out]")

    args = inputs + ["-filter_complex", ";".join(graph), "-map", "[out]", "-frames:v", str(n)] + ENC + [str(out)]
    config.run_ffmpeg_checked(args, what=f"Rendering shot {shot['id']}", timeout=1800)
    return out


def render_before_after(shot: dict, out: Path, w: int, h: int, look: str, vignette: bool, grain: bool,
                        framing: str, cache: Path, dims: dict, labels: list[str]) -> Path:
    fps = config.FPS
    n = int(shot["frames"])
    td = 15  # wipe length in frames
    fa = (n + td) // 2
    fb = n + td - fa
    a = dict(shot, frames=fa, text=labels[0], text_position="top", motion="zoom_in", effect="none",
             speed=1.0, ramp="none", text_scale=0.85)
    aft = shot["after"]
    b = dict(aft, frames=fb, text=labels[1], text_position="top", motion="zoom_in", effect="none",
             speed=1.0, ramp="none", text_scale=0.85)
    pa = out.with_name(out.stem + "_a.mp4")
    pb = out.with_name(out.stem + "_b.mp4")
    render_shot(a, pa, w, h, look, vignette, grain, framing, cache, dims, fade_in=False)
    render_shot(b, pb, w, h, look, vignette, grain, framing, cache, dims, fade_in=False)
    dur = n / fps
    tail = [f"xfade=transition=wipeleft:duration={td / fps:.4f}:offset={(fa - td) / fps:.4f}"]
    if shot.get("transition") == "flash":
        tail.append("fade=t=in:st=0:d=0.2:color=white")
    elif shot.get("transition") == "dip_black":
        tail.append("fade=t=in:st=0:d=0.3")
    if shot.get("next_transition") in ("dip_black", "end"):
        tail.append(f"fade=t=out:st={dur - 0.3:.3f}:d=0.3")
    tail.append("format=yuv420p")
    args = ["-i", str(pa), "-i", str(pb), "-filter_complex",
            "[0:v]settb=AVTB,fps=30[a];[1:v]settb=AVTB,fps=30[b];[a][b]" + ",".join(tail) + "[out]",
            "-map", "[out]", "-frames:v", str(n)] + ENC + [str(out)]
    config.run_ffmpeg_checked(args, what=f"Rendering before/after {shot['id']}", timeout=1800)
    for p in (pa, pb):
        try:
            p.unlink()
        except OSError:
            pass
    return out


LOUD = "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000"   # social-media loudness


def audio_graph(clip: str | None, music: str | None, fade: str, fix: bool, music_vol: float) -> str:
    """Filter graph ending in [a]: clip sound (cleaned up), music (ducked under it), even loudness."""
    g = []
    if clip:
        g.append(f"[{clip}]" + ("highpass=f=80,afftdn=nf=-25" if fix else "anull") + "[c]")
    if music:
        g.append(f"[{music}]volume={music_vol:.2f},{fade}[m0]")
    if clip and music:
        if fix:   # duck: music drops while there is sound in the clips
            g.append("[c]asplit=2[c1][c2];[m0][c2]sidechaincompress=threshold=0.02:ratio=12:attack=15:release=400[m]")
            g.append("[c1][m]amix=inputs=2:duration=longest:normalize=0" + (f",{LOUD}" if fix else "") + "[a]")
        else:
            g.append("[c][m0]amix=inputs=2:duration=longest:normalize=0[a]")
    elif clip:
        g.append("[c]" + (LOUD if fix else "anull") + "[a]")
    else:
        g.append("[m0]" + (LOUD if fix else "anull") + "[a]")
    return ";".join(g)


def _clip_audio(shots: list[dict], has_audio: dict, out_dir: Path, keep_all: bool = True) -> Path | None:
    """Original sound of the video shots (real-time shots only), silence elsewhere,
    as one WAV that lines up with the picture sample for sample."""
    adir = out_dir / "_audio"
    adir.mkdir(exist_ok=True)
    parts, used = [], 0
    for k, s in enumerate(shots):
        dur = int(s["frames"]) / config.FPS
        wav = adir / f"a_{k:03d}.wav"
        voice = s.get("audio")
        ok = bool(voice) or (keep_all and s["kind"] == "video" and "after" not in s and has_audio.get(s["id"])
                             and abs(float(s.get("speed") or 1.0) - 1.0) < 0.01 and (s.get("ramp") or "none") == "none")
        if ok:
            src, sin = (voice["path"], voice["src_in"]) if voice else (s["path"], s.get("src_in", 0.0))
            fd = 0.006 if voice else min(0.02, dur / 4)
            p = config.run_ffmpeg(["-ss", f"{sin:.3f}", "-t", f"{dur + 0.2:.3f}", "-i", src,
                                   "-vn", "-ac", "2", "-ar", "48000",
                                   "-af", f"apad,afade=t=in:d={fd:.3f},afade=t=out:st={dur - fd:.3f}:d={fd:.3f}",
                                   "-t", f"{dur:.5f}", "-c:a", "pcm_s16le", str(wav)], timeout=600)
            ok = p.returncode == 0 and wav.exists()
        if ok:
            used += 1
        else:
            config.run_ffmpeg_checked(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{dur:.5f}",
                                       "-c:a", "pcm_s16le", str(wav)], what="Building clip sound")
        parts.append(wav)
    if not used:
        return None
    lst = adir / "list.txt"
    lst.write_text("".join("file '" + p.resolve().as_posix().replace("'", "'\\''") + "'\n" for p in parts),
                   encoding="utf-8")
    out = adir / "clip_sound.wav"
    config.run_ffmpeg_checked(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)],
                              what="Building clip sound")
    return out


def render_plan(plan: dict, project: dict, out_dir: Path, settings: dict, music: str | None,
                progress) -> dict:
    w, h = config.ASPECTS[plan["aspect"]]
    out_dir.mkdir(parents=True, exist_ok=True)
    clips_dir = out_dir / "clips"
    clips_dir.mkdir(exist_ok=True)
    cache = config.project_dir(project["folder"]) / "render_cache"
    cache.mkdir(exist_ok=True)
    dims = {i["id"]: (i.get("w", 0), i.get("h", 0)) for i in project["items"]}
    framing = settings.get("framing", "crop")
    labels = plan.get("before_after_labels") or ["BEFORE", "AFTER"]
    shots = plan["shots"]
    if any(s.get("hdr") for s in shots) and not _hdr_chain():
        plan["warnings"].append("Some clips are HDR and this ffmpeg build cannot tone-map them, "
                                "so they may look flat or washed out.")
    for s in shots:
        if "after" in s:
            dims.setdefault(s["after"]["id"], (0, 0))

    def job(k: int, s: dict) -> Path:
        out = clips_dir / f"shot_{k + 1:03d}_{s['id']}.mp4"
        if "after" in s:
            return render_before_after(s, out, w, h, plan["look"], plan["vignette"], plan["grain"],
                                       framing, cache, dims, labels)
        kk = planner.STRENGTH_K.get(s.get("strength") or plan.get("intensity") or "medium", 1.0)
        return render_shot(dict(s, _k=kk), out, w, h, plan["look"], plan["vignette"], plan["grain"], framing, cache, dims)

    paths: list[Path | None] = [None] * len(shots)
    done = 0
    workers = max(1, min(3, (os.cpu_count() or 4) // 3))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(job, k, s): k for k, s in enumerate(shots)}
        for f in as_completed(futs):
            k = futs[f]
            paths[k] = f.result()
            shots[k]["clip"] = paths[k].name
            done += 1
            progress(f"Rendering shots {done}/{len(shots)}", 0.05 + 0.8 * done / len(shots))

    from . import brand as brandmod
    bk = brandmod.get(settings.get("brand"))
    main_dur = plan["duration"]
    all_paths = list(paths)
    frames_list = [int(s["frames"]) for s in shots]
    if bk and bk["outro"]["on"]:
        progress("Rendering the outro card", 0.86)
        op = brandmod.render_outro(bk, w, h, config.FPS, clips_dir / f"shot_{len(shots) + 1:03d}_outro.mp4",
                                   cache, ENC)
        all_paths.append(op)
        frames_list.append(int(round(bk["outro"]["duration"] * config.FPS)))

    progress("Joining shots", 0.88)
    lst = out_dir / "concat.txt"
    lst.write_text("".join("file '" + p.resolve().as_posix().replace("'", "'\\''") + "'\n" for p in all_paths),
                   encoding="utf-8")
    silent = out_dir / "edit_no_music.mp4"
    joined = out_dir / "_joined.mp4" if bk else silent
    config.run_ffmpeg_checked(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy",
                               "-movflags", "+faststart", str(joined)], what="Joining shots")
    if bk:
        wm = brandmod.watermark_png(bk, w, h, cache)
        if wm:
            progress("Adding the logo", 0.9)
            x, y = brandmod.watermark_xy(bk, w, h)
            config.run_ffmpeg_checked(["-i", str(joined), "-i", str(wm), "-filter_complex",
                                       f"[0:v][1:v]overlay={x}:{y}:enable='lt(t,{main_dur:.3f})',format=yuv420p[v]",
                                       "-map", "[v]", *ENC, "-movflags", "+faststart", str(silent)],
                                      what="Adding the logo", timeout=3600)
            joined.unlink(missing_ok=True)
        else:
            joined.replace(silent)
    final = silent
    total = sum(frames_list) / config.FPS
    plan["total_duration"] = round(total, 3)
    clip_wav = None
    keep_all = settings.get("clip_sound") == "keep"
    if keep_all or any(s.get("audio") for s in shots):   # spoken phrases always keep their sound
        progress("Building clip sound", 0.91)
        clip_wav = _clip_audio(shots, {i["id"]: i.get("has_audio") for i in project["items"]}, out_dir, keep_all)
    has_music = bool(music and Path(music).exists())
    if has_music or clip_wav:
        progress("Adding sound", 0.93)
        final = out_dir / "edit.mp4"
        start = float(settings.get("music_start") or 0.0)
        fade = min(0.8, total / 4)
        fo = f"afade=t=out:st={max(0.0, total - fade):.3f}:d={fade:.3f}"
        args = ["-i", str(silent)]
        if clip_wav:
            args += ["-i", str(clip_wav)]
        if has_music:
            args += ["-ss", f"{start:.3f}", "-i", str(music)]
        fix = settings.get("audio_fix", "on") != "off"
        graph = audio_graph("1:a" if clip_wav else None,
                            ("2:a" if clip_wav else "1:a") if has_music else None, fo, fix,
                            0.45 if fix else 0.3) if clip_wav else audio_graph(None, "1:a", fo, fix, 1.0)
        args += ["-filter_complex", graph, "-map", "0:v", "-map", "[a]"]
        args += ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}",
                 "-movflags", "+faststart", str(final)]
        config.run_ffmpeg_checked(args, what="Adding sound")
    try:
        lst.unlink()
    except OSError:
        pass

    progress("Writing Resolve timeline", 0.97)
    xml = out_dir / "timeline_for_resolve.fcpxml"
    mix = None
    if final != silent:   # the sound mix as its own file, so Resolve gets the music and voices too
        mix = out_dir / "sound_mix.wav"
        if config.run_ffmpeg(["-i", str(final), "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(mix)],
                             timeout=600).returncode != 0:
            mix = None
    marks = []
    for s in shots:
        m = s["id"]
        if s.get("said"):
            m += f' · says: "{s["said"]}"'
        elif s.get("voice"):
            m += f' · over the voice of {s["voice"]["seg"]}'
        if s.get("text"):
            m += f' · text: {s["text"]}'
        if s.get("effect") not in (None, "none"):
            m += f' · {s["effect"]}'
        marks.append(m)
    if len(all_paths) > len(shots):
        marks.append("Outro card")
    fcpxml.write(xml, plan["title"], list(zip(all_paths, frames_list)), w, h, config.FPS, audio=mix, markers=marks)
    with open(out_dir / "shot_list.csv", "w", newline="", encoding="utf-8-sig") as f:
        wr = csv.writer(f)
        wr.writerow(["#", "timeline_in_s", "duration_s", "shot_id", "type", "source_file", "source_in_s",
                     "speed", "ramp", "motion", "transition", "effect", "text", "rendered_clip"])
        for k, s in enumerate(shots):
            wr.writerow([k + 1, s["timeline_in"], round(s["duration"], 3),
                         s["id"] + (" -> " + s["after"]["id"] if "after" in s else ""), s["kind"], s["path"],
                         s.get("src_in", ""), s.get("speed", ""), s.get("ramp", ""), s.get("motion", ""),
                         s.get("transition", ""), s.get("effect", ""), s.get("text", ""), s.get("clip", "")])
    (out_dir / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    progress("Done", 1.0)
    return {"video": str(final), "fcpxml": str(xml), "out_dir": str(out_dir)}
