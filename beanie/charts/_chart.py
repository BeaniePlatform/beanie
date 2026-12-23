"""The Chart object: the result of every chart function."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from beanie._optional import install_command
from beanie.charts import _markup as mk
from beanie.charts._kinds import ChartKind
from beanie.charts._parts import ROOT_FONT
from beanie.charts._tokens import THEMES
from beanie.exceptions import ChartError, ChartExtraError

# Elements that only the script of a page uses: left out of a static
# picture. The patterns stop at the first ">" of a tag. That is safe because
# every attribute value and every text that comes from the data is escaped
# by `_markup` (">" becomes "&gt;", "<" becomes "&lt;"), so a ">" or a "<"
# in the markup is always the end or the start of a tag we wrote ourselves,
# and a text with "bc-cross" in it cannot start a match (tests: hostile
# names and titles in test_chart.py).
_SCRIPT_ONLY = re.compile(
    r'<line [^>]*class="bc-cross"[^>]*/>'
    r'|<rect [^>]*class="bc-hit"[^>]*/>'
    r'|<text [^>]*class="bc-note"[^>]*>.*?</text>'
)
# only a whole fill or stroke value that we wrote is a color variable; a text
# of the data that looks like one is never rewritten
_VARIABLE = re.compile(
    r'\b((?:fill|stroke)=")var\(--bc-([a-z0-9-]+),#[0-9a-fA-F]{3,8}\)"'
)
_STATIC = Path(__file__).parent
_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
MIN_SCALE = 0.5
MAX_SCALE = 4.0
MAX_PIXELS = 40_000_000  # width * height of a PNG after the scale


def chart_id(spec: dict[str, Any]) -> str:
    """A stable id from the content of the chart."""
    return "bc-" + mk.short_hash(mk.spec_json(spec))


class Chart:
    """
    A chart. `svg()` is a static picture (no script), `html()` is the figure
    for a page that loads `beanie-charts.js`, `png()` needs the extra
    `charts`, `save(path)` writes an `.svg` or a `.png`.
    """

    def __init__(
        self,
        *,
        kind: ChartKind,
        title: str,
        description: str,
        width: int,
        height: int,
        body: str,
        spec: dict[str, Any],
        table: str,
    ) -> None:
        self.kind = kind
        self.title = title
        self.description = description
        self.width = width
        self.height = height
        self._body = body
        self._spec = spec
        self._table = table

    # -- the id and the root of the svg ---------------------------------

    @property
    def id(self) -> str:
        """A stable id from the content of the chart."""
        return chart_id(self._spec)

    def _figure_id(self, id: str | None) -> str:
        if id is None:
            return self.id
        if not isinstance(id, str) or not _ID.fullmatch(id):
            raise ChartError(
                "id is letters, digits, hyphen and underscore, starting "
                f"with a letter, at most 64 characters, not {mk.clean(id, 40)!r}",
                hint='Use an id like "sales-2026" that starts with a letter.',
            )
        return id

    def _root(self, standalone: bool, figure_id: str) -> str:
        attributes: dict[str, object] = {
            "class_": "bc-svg",
            "xmlns": "http://www.w3.org/2000/svg",
            "viewBox": f"0 0 {self.width} {self.height}",
            "role": "img" if standalone else "group",
            "aria-labelledby": f"{figure_id}-t {figure_id}-d",
            **ROOT_FONT,
        }
        if standalone:
            attributes["width"] = self.width
            attributes["height"] = self.height
        heading = mk.element(
            "title", {"id": f"{figure_id}-t"}, mk.text(self.title or "Chart")
        ) + mk.element(
            "desc", {"id": f"{figure_id}-d"}, mk.text(self.description, 400)
        )
        # ids made from the hash inside the body (clip paths) follow the id
        body = self._body.replace(self.id, figure_id)
        return f"<svg {mk.attrs(attributes)}>{heading}{body}</svg>"

    # -- the outputs -----------------------------------------------------

    def svg(self, theme: str = "light", id: str | None = None) -> str:
        """
        The picture as one `<svg>` string, with no script. `theme` is
        "light" or "dark" (the colors are written into the file) or "auto"
        (a `<style>` in the file follows `prefers-color-scheme`). "auto" is
        for a file or an `<img>`; a page with a strict `style-src` policy
        blocks that `<style>` when the svg is inline, use `html()` there
        (it takes its colors from `beanie-charts.css`). `id` is the prefix
        of the ids inside the picture; give a different one to every chart
        you put inline on one page (the default is a hash of the content,
        so two equal charts would share ids).
        """
        figure_id = self._figure_id(id)
        root = _SCRIPT_ONLY.sub(
            "", self._root(standalone=True, figure_id=figure_id)
        )
        if isinstance(theme, str) and theme in THEMES:
            return _resolve(root, theme)
        if isinstance(theme, str) and theme == "auto":
            # the style is written for this picture by its id: inline in a
            # page, a bare `svg{...}` would change every chart of the page
            root = root.replace("<svg ", f'<svg id="{figure_id}" ', 1)
            return root.replace("</svg>", _auto_style(figure_id) + "</svg>")
        raise ChartError(
            f"theme must be 'light', 'dark' or 'auto', not {mk.clean(theme, 20)!r}",
            hint='Pass theme="light", theme="dark" or theme="auto".',
        )

    def html(
        self, *, export: bool = True, id: str | None = None, zoom: bool = True
    ) -> str:
        """
        The figure for a page: an inline `<svg>`, an inert spec for
        `beanie-charts.js`, the export buttons (hidden until the script
        starts) and the table view. The page loads `beanie-charts.css` and
        `beanie-charts.js`. The id of the figure is a hash of the content;
        two equal charts on one page need different ones, so pass `id`.
        `zoom` is True by default: the script lets the reader zoom into a
        line, area, bar, histogram, scatter or bubble chart (three buttons,
        a mouse drag, Ctrl and the wheel, the keys + - 0). `zoom=False` gives
        a chart without zoom and without the buttons, for example for one of
        several charts on a page. Heatmaps, funnels and small multiples have
        no zoom whatever the value.
        """
        for flag, value in (("export", export), ("zoom", zoom)):
            if not isinstance(value, bool):
                raise ChartError(
                    f"{flag} is True or False",
                    hint="Pass True or False for this option.",
                )
        figure_id = self._figure_id(id)
        tools = ""
        if export:
            tools = mk.element(
                "div",
                {"class_": "bc-tools", "hidden": True},
                mk.element(
                    "button",
                    {"type": "button", "class_": "bc-btn", "data-act": "svg"},
                    "Save SVG",
                )
                + mk.element(
                    "button",
                    {"type": "button", "class_": "bc-btn", "data-act": "png"},
                    "Save PNG",
                ),
            )
        tip = mk.element(
            "div",
            {
                "class_": "bc-tip",
                "role": "status",
                "aria-live": "polite",
                "hidden": True,
            },
            "",
        )
        spec = (
            '<script type="application/json" class="bc-spec">'
            f"{mk.spec_json(self._spec)}</script>"
        )
        return mk.element(
            "figure",
            {
                "class_": "bc",
                "data-beanie-chart": self.kind,
                "data-zoom": None if zoom else "off",
                "id": figure_id,
            },
            self._root(standalone=False, figure_id=figure_id)
            + tip
            + tools
            + spec
            + self._table,
        )

    def png(self, theme: str = "light", scale: float = 2.0) -> bytes:
        """The picture as PNG bytes. Needs the extra `charts`."""
        if not isinstance(theme, str) or theme not in THEMES:
            raise ChartError(
                f"a PNG needs the theme 'light' or 'dark', not {mk.clean(theme, 20)!r}",
                hint='Pass theme="light" or theme="dark" to png().',
            )
        try:
            import resvg_py
        except ImportError as error:
            raise ChartExtraError(
                "chart.png() needs the extra 'charts': "
                f"{install_command('charts')}",
                hint=f"Run {install_command('charts')}, then call png() again.",
            ) from error
        if (
            isinstance(scale, bool)
            or not isinstance(scale, (int, float))
            or not MIN_SCALE <= scale <= MAX_SCALE
        ):
            raise ChartError(
                f"scale is a number from {MIN_SCALE} to {MAX_SCALE}, "
                f"not {mk.clean(repr(scale), 20)}",
                hint="Pass a number in the range, for example two for twice the size.",
            )
        if self.width * self.height * scale * scale > MAX_PIXELS:
            raise ChartError(
                "the PNG would have more than "
                f"{MAX_PIXELS // 1_000_000} million pixels: use a smaller "
                "scale or a smaller chart",
                hint="Pass a smaller scale or draw a smaller chart.",
            )
        fonts = sorted(str(p) for p in (_STATIC / "fonts").glob("*.ttf"))
        return resvg_py.svg_to_bytes(
            svg_string=self.svg(theme),
            font_files=fonts,
            skip_system_fonts=True,
            zoom=scale,
        )

    def save(
        self, path: str | Path, theme: str = "light", scale: float = 2.0
    ) -> None:
        """Write the chart to a file: `.svg` or `.png` (the extra). `scale`
        is the size of a PNG, 2.0 by default (it is not used for `.svg`)."""
        target = Path(path)
        suffix = target.suffix.lower()
        if suffix == ".svg":
            target.write_text(self.svg(theme), encoding="utf-8")
        elif suffix == ".png":
            target.write_bytes(self.png(theme, scale))
        else:
            raise ChartError(
                f"save() writes .svg or .png, not {mk.clean(suffix, 12)!r}",
                hint="Give a file name that ends with .svg or .png.",
            )

    def _repr_svg_(self) -> str:
        return self.svg("light")


def _resolve(markup: str, theme: str) -> str:
    colors = THEMES[theme]
    return _VARIABLE.sub(
        lambda m: f'{m.group(1)}{colors[m.group(2)]}"', markup
    )


def _auto_style(figure_id: str) -> str:
    def block(name: str) -> str:
        return "".join(
            f"--bc-{token}:{value};" for token, value in THEMES[name].items()
        )

    return (
        "<style>"
        f"#{figure_id}{{{block('light')}}}"
        "@media (prefers-color-scheme: dark)"
        f"{{#{figure_id}{{{block('dark')}}}}}"
        "</style>"
    )
