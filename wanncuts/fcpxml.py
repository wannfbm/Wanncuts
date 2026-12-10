"""Write a cuts-only FCPXML 1.9 timeline that DaVinci Resolve can import
(File > Import > Timeline). Each rendered shot is one clip on the timeline."""
from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import quoteattr


def _t(frames: int, fps: int) -> str:
    return f"{frames * 100}/{fps * 100}s"


def write(out: Path, title: str, clips: list[tuple[Path, int]], w: int, h: int, fps: int) -> Path:
    total = sum(n for _, n in clips)
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', "<!DOCTYPE fcpxml>", '<fcpxml version="1.9">',
             "  <resources>",
             f'    <format id="r0" name="FFVideoFormatRateUndefined" frameDuration="100/{fps * 100}s" '
             f'width="{w}" height="{h}"/>']
    for k, (p, n) in enumerate(clips):
        uri = Path(p).resolve().as_uri()
        lines.append(f'    <asset id="r{k + 1}" name={quoteattr(Path(p).stem)} start="0s" '
                     f'duration="{_t(n, fps)}" hasVideo="1" format="r0" videoSources="1">')
        lines.append(f'      <media-rep kind="original-media" src={quoteattr(uri)}/>')
        lines.append("    </asset>")
    lines += ["  </resources>", "  <library>", '    <event name="WannCuts">',
              f"      <project name={quoteattr(title)}>",
              f'        <sequence format="r0" duration="{_t(total, fps)}" tcStart="0s" tcFormat="NDF">',
              "          <spine>"]
    off = 0
    for k, (p, n) in enumerate(clips):
        lines.append(f'            <asset-clip ref="r{k + 1}" name={quoteattr(Path(p).stem)} '
                     f'offset="{_t(off, fps)}" start="0s" duration="{_t(n, fps)}" format="r0" tcFormat="NDF"/>')
        off += n
    lines += ["          </spine>", "        </sequence>", "      </project>", "    </event>",
              "  </library>", "</fcpxml>", ""]
    out.write_text("\n".join(lines), encoding="utf-8")
    return out
