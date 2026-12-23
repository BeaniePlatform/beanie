"""Make the Inter files of beanie.charts from the official Inter 4.1 release.

Usage: python tools/make_chart_fonts.py <folder with the unpacked release> [output root]

The release is https://github.com/rsms/inter (SIL Open Font License 1.1). The
script cuts Regular, SemiBold and Bold to Latin, Latin Extended, Greek,
Cyrillic, punctuation, arrows, the minus sign and the euro, and writes:

  beanie/charts/fonts/Inter-Regular.ttf, Inter-SemiBold.ttf, Inter-Bold.ttf
      the files the PNG export (resvg) reads; it cannot read woff2
  beanie/charts/fonts/Inter-OFL.txt, NOTICE.txt
      the license and the notice that the OFL asks to keep with the font
  beanie/charts/static/beanie-charts-font.js
      one line, window.BeanieChartsFont = {"400": base64 woff2, "600": ...},
      loaded by a page that wants the picture export in the browser

Needs fonttools and brotli. The glyphs are not changed.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont

UNICODES = (
    "U+0020-007E,U+00A0-00FF,U+0100-024F,U+0370-03FF,U+0400-04FF,"
    "U+2010-2027,U+2030-203A,U+2190-2193,U+2212,U+20AC"
)
FILES = ("Inter-Regular", "Inter-SemiBold", "Inter-Bold")
FEATURES = ["kern", "liga", "calt", "tnum", "ss01", "cv11"]


HEADER = (
    "/* Inter, Copyright (c) 2016 The Inter Project Authors "
    "(https://github.com/rsms/inter), SIL Open Font License 1.1, "
    "beanie/charts/fonts/Inter-OFL.txt */\n"
)


def cut(source: Path, flavor: str | None) -> bytes:
    options = subset.Options()
    options.flavor = flavor
    options.layout_features = FEATURES
    options.name_IDs = ["*"]
    options.hinting = False
    font = subset.load_font(str(source), options)
    subsetter = subset.Subsetter(options)
    subsetter.populate(unicodes=subset.parse_unicodes(UNICODES))
    subsetter.subset(font)
    buffer = io.BytesIO()
    subset.save_font(font, buffer, options)
    return buffer.getvalue()


def main(release: Path, root: Path) -> None:
    fonts = root / "beanie" / "charts" / "fonts"
    static = root / "beanie" / "charts" / "static"
    fonts.mkdir(parents=True, exist_ok=True)
    static.mkdir(parents=True, exist_ok=True)
    notice_lines = []
    embedded: dict[str, str] = {}
    for name in FILES:
        source = next(release.rglob(name + ".woff2"))
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        notice_lines.append(f"{name}.woff2 (source) sha256 {digest}")
        (fonts / f"{name}.ttf").write_bytes(cut(source, None))
        weight = {"Regular": "400", "SemiBold": "600"}.get(name.split("-")[1])
        if weight:
            embedded[weight] = base64.b64encode(cut(source, "woff2")).decode()
    # the check that the file is a font and keeps its name records
    for name in FILES:
        TTFont(str(fonts / f"{name}.ttf"))["name"].getDebugName(1)
    license_text = next(release.rglob("LICENSE.txt")).read_text(
        encoding="utf-8"
    )
    (fonts / "Inter-OFL.txt").write_text(
        license_text, encoding="utf-8", newline="\n"
    )
    (fonts / "NOTICE.txt").write_text(
        "The files Inter-Regular.ttf, Inter-SemiBold.ttf and Inter-Bold.ttf are\n"
        "Inter 4.1 (https://github.com/rsms/inter), Copyright (c) 2016 The Inter\n"
        "Project Authors, licensed under the SIL Open Font License 1.1 (see\n"
        "Inter-OFL.txt). They were cut to Latin, Latin Extended, Greek, Cyrillic,\n"
        "punctuation, arrows, the minus sign and the euro with fonttools\n"
        "(tools/make_chart_fonts.py); the glyphs are not changed.\n\n"
        + "\n".join(notice_lines)
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (static / "beanie-charts-font.js").write_text(
        HEADER
        + "window.BeanieChartsFont="
        + json.dumps(embedded, separators=(",", ":"))
        + ";\n",
        encoding="utf-8",
        newline="\n",
    )
    for name in FILES:
        print(name, (fonts / f"{name}.ttf").stat().st_size)
    print(
        "beanie-charts-font.js",
        (static / "beanie-charts-font.js").stat().st_size,
    )


if __name__ == "__main__":
    main(
        Path(sys.argv[1]),
        Path(sys.argv[2]) if len(sys.argv) > 2 else Path("."),
    )
