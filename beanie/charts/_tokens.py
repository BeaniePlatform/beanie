"""Colors, themes and limits of the charts."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

# The limits. A chart over a limit raises ChartError (the script of the
# browser checks the same numbers and draws nothing above them).
MAX_SERIES = 8
MAX_POINTS = 2000
MAX_CATEGORIES = 200
MAX_CELLS = 5000
MAX_LABEL = 120
MAX_NAME = 60
MAX_TIP = 160
MAX_DOTS = 120

# The categorical palette, in this fixed order, aligned with the Admin Option C
# data palette (teal, blue, amber first; no brand red) and validated against
# the surfaces below (light and dark).
PALETTE_LIGHT = (
    "#0e7c70",
    "#3a6db5",
    "#b86e00",
    "#6b3fa0",
    "#1f7a44",
    "#a3205f",
    "#3c47a3",
    "#9e4a1c",
)
PALETTE_DARK = (
    "#3fc1b0",
    "#6f9bdc",
    "#e0a24a",
    "#b892e6",
    "#5ec98a",
    "#e884b4",
    "#98a2f2",
    "#e89464",
)

# The blue ramp (steps 100 to 700) for heatmap and funnel.
RAMP_LIGHT = (
    "#cde2fb",
    "#9ec5f4",
    "#6da7ec",
    "#3987e5",
    "#256abf",
    "#184f95",
    "#0d366b",
)
RAMP_DARK = (
    "#0d366b",
    "#184f95",
    "#256abf",
    "#3987e5",
    "#6da7ec",
    "#9ec5f4",
    "#cde2fb",
)


def _theme(
    palette: tuple[str, ...],
    ramp: tuple[str, ...],
    base: Mapping[str, str],
) -> Mapping[str, str]:
    colors = dict(base)
    for number, color in enumerate(palette, start=1):
        colors[f"s{number}"] = color
    for number, color in enumerate(ramp, start=1):
        colors[f"seq-{number}"] = color
    return MappingProxyType(colors)


THEMES: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        "light": _theme(
            PALETTE_LIGHT,
            RAMP_LIGHT,
            {
                "surface": "#ffffff",
                "ink": "#0b0b0b",
                "ink2": "#52514e",
                "muted": "#6b6a65",
                "grid": "#e1e0d9",
                "axis": "#c3c2b7",
                "accent": "#0e7c70",
                "ctx": "#898781",
                "other": "#898781",
            },
        ),
        "dark": _theme(
            PALETTE_DARK,
            RAMP_DARK,
            {
                "surface": "#1c1818",
                "ink": "#f0efec",
                "ink2": "#c3c2b7",
                "muted": "#898781",
                "grid": "#2c2c2a",
                "axis": "#383835",
                "accent": "#3fc1b0",
                "ctx": "#898781",
                "other": "#898781",
            },
        ),
    }
)

# The names of the color tokens, in the order the css file writes them.
TOKEN_NAMES = tuple(THEMES["light"])

FONT = "Inter, system-ui, sans-serif"
