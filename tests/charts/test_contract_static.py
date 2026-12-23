"""Contract tests for static chart assets: CSS tokens, fonts, licenses, PNG rendering, and contrast."""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
from pathlib import Path

import pytest

from beanie import charts
from tests.charts.helpers import auto_theme_vars, css_variables, every_chart
from tests.support.contrast import contrast
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

PACKAGE = Path(charts.__file__).parent
CSS = (PACKAGE / "static" / "beanie-charts.css").read_text(encoding="utf-8")
PROBE_CHART = charts.bar([{"k": "a", "v": 1}, {"k": "b", "v": 2}], "k", "v")
LIGHT_TOKENS, DARK_TOKENS = auto_theme_vars(PROBE_CHART)


def test_the_css_defines_every_token_for_light_and_dark():
    root = CSS[: CSS.index("@media")]
    dark_media = CSS[
        CSS.index("@media") : CSS.index(':root[data-theme="dark"]')
    ]
    dark_scope = CSS[
        CSS.index(':root[data-theme="dark"]') : CSS.index(".bc {")
    ]
    assert css_variables(root) == LIGHT_TOKENS
    assert css_variables(dark_media) == DARK_TOKENS
    assert css_variables(dark_scope) == DARK_TOKENS


def test_the_css_follows_the_pattern_of_the_site():
    assert "@media (prefers-color-scheme: dark)" in CSS
    assert ':root:not([data-theme="light"])' in CSS
    assert ':root[data-theme="dark"]' in CSS


def test_every_variable_of_the_markup_is_defined_in_the_css():
    start = dt.date(2025, 10, 12)
    rows = [
        {
            "day": start + dt.timedelta(days=i),
            "revenue": 100.0 + 10 * i,
            "orders": 5 + i,
        }
        for i in range(10)
    ]
    markup = charts.line(
        rows, "day", ["revenue", "orders"], accent="orders"
    ).html()
    used = set(re.findall(r"var\(--bc-([a-z0-9-]+),", markup))
    assert used
    assert used <= set(LIGHT_TOKENS)
    for token in used:
        assert f"--bc-{token}:" in CSS


def test_the_css_holds_the_states_the_script_needs():
    for rule in (
        "[hidden]",
        ".bc-off",
        ".bc-hot",
        ".bc-tip",
        "forced-colors",
        ":focus-visible",
    ):
        assert rule in CSS


def test_a_wide_table_scrolls_in_its_own_box():
    block = CSS[CSS.index(".bc-table table {") :].split("}")[0]
    assert "overflow-x: auto" in block
    assert "max-width: 100%" in block


def test_the_css_has_no_script_and_no_outside_url():
    assert "url(" not in CSS
    assert "@import" not in CSS
    assert "expression(" not in CSS


def test_the_inter_files_come_with_the_license_and_the_notice():
    fonts = PACKAGE / "fonts"
    names = sorted(p.name for p in fonts.iterdir())
    assert names == [
        "Inter-Bold.ttf",
        "Inter-OFL.txt",
        "Inter-Regular.ttf",
        "Inter-SemiBold.ttf",
        "NOTICE.txt",
    ]
    license_text = (fonts / "Inter-OFL.txt").read_text(encoding="utf-8")
    assert "Copyright (c) 2016 The Inter Project Authors" in license_text
    assert "SIL OPEN FONT LICENSE Version 1.1" in license_text
    notice = (fonts / "NOTICE.txt").read_text(encoding="utf-8")
    assert "Inter 4.1" in notice
    assert "sha256" in notice
    for name in ("Inter-Regular", "Inter-SemiBold", "Inter-Bold"):
        assert (fonts / f"{name}.ttf").read_bytes()[:4] == b"\x00\x01\x00\x00"


def test_the_font_script_is_one_line_of_data():
    text = (PACKAGE / "static" / "beanie-charts-font.js").read_text(
        encoding="utf-8"
    )
    header, body = text.split("\n", 1)
    assert header.startswith("/* Inter, Copyright (c) 2016 The Inter Project")
    assert "SIL Open Font License 1.1" in header
    assert "beanie/charts/fonts/Inter-OFL.txt" in header
    assert "http" not in header.replace("https://github.com/rsms/inter", "")
    assert body.startswith("window.BeanieChartsFont=")
    assert body.count("\n") == 1
    data = json.loads(body[len("window.BeanieChartsFont=") :].rstrip(";\n"))
    assert sorted(data) == ["400", "600"]
    for weight, encoded in data.items():
        assert base64.b64decode(encoded)[:4] == b"wOF2", weight


def test_the_repository_notice_names_the_font():
    notice = (REPOSITORY / "NOTICE").read_text(encoding="utf-8")
    assert "Inter 4.1" in notice
    assert "SIL Open Font License" in notice


@pytest.mark.parametrize(
    "name", ["beanie-charts.css", "beanie-charts-font.js"]
)
def test_static_files_are_plain_ascii(name):
    text = (PACKAGE / "static" / name).read_text(encoding="utf-8")
    assert text.isascii()


@pytest.mark.parametrize("name", list(every_chart()))
def test_every_chart_has_a_png_and_a_dark_svg(name):
    pytest.importorskip("resvg_py")
    chart = every_chart()[name]
    png = chart.png()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert chart.png(theme="dark", scale=1.0)[:4] == b"\x89PNG"
    assert "var(--bc-" not in chart.svg(theme="dark")


def test_the_notice_and_the_docs_name_resvg_and_its_license():
    notice = (REPOSITORY / "NOTICE").read_text(encoding="utf-8")
    assert "resvg-py (MIT License" in notice
    assert "Apache-2.0 OR MIT" in notice
    page = (REPOSITORY / "docs" / "frame" / "charts.md").read_text(
        encoding="utf-8"
    )
    assert "made with resvg-py (MIT)" in page
    pyproject = (REPOSITORY / "pyproject.toml").read_text(encoding="utf-8")
    assert "check the licenses of the wheel again" in pyproject


ADMIN_CSS = (
    REPOSITORY / "beanie" / "platform" / "admin" / "static" / "admin.css"
).read_text(encoding="utf-8")


def _admin_css_tokens(opening: str) -> dict[str, str]:
    start = ADMIN_CSS.index(opening)
    block = ADMIN_CSS[
        ADMIN_CSS.index("{", start) + 1 : ADMIN_CSS.index("}", start)
    ]
    return dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\s*;", block))


ADMIN_LIGHT = _admin_css_tokens(":root {")
ADMIN_DARK = _admin_css_tokens(':root[data-theme="dark"]')


@pytest.mark.parametrize(
    "theme,colors",
    [("light", LIGHT_TOKENS), ("dark", DARK_TOKENS)],
)
@pytest.mark.parametrize("token", ["muted", "ink2", "ink"])
def test_text_colors_pass_aa_for_small_text(theme, colors, token):
    assert contrast(colors[token], colors["surface"]) >= 4.5, (theme, token)


def test_chart_surface_matches_admin_surface_in_both_themes():
    assert LIGHT_TOKENS["surface"] == ADMIN_LIGHT["surface"]
    assert DARK_TOKENS["surface"] == ADMIN_DARK["surface"]


def test_chart_palette_uses_admin_option_c_data_colors():
    assert LIGHT_TOKENS["accent"] == ADMIN_LIGHT["seg-string"]
    assert DARK_TOKENS["accent"] == ADMIN_DARK["seg-string"]
    assert LIGHT_TOKENS["s1"] == ADMIN_LIGHT["seg-string"]
    assert DARK_TOKENS["s1"] == ADMIN_DARK["seg-string"]
    assert LIGHT_TOKENS["s2"] == ADMIN_LIGHT["seg-number"]
    assert DARK_TOKENS["s2"] == ADMIN_DARK["seg-number"]
    assert LIGHT_TOKENS["s3"] == ADMIN_LIGHT["seg-odd"]
    assert DARK_TOKENS["s3"] == ADMIN_DARK["seg-odd"]


@pytest.mark.parametrize(
    "theme,colors",
    [("light", LIGHT_TOKENS), ("dark", DARK_TOKENS)],
)
def test_accent_and_categorical_palette_meet_wcag_contrast(theme, colors):
    assert contrast(colors["accent"], colors["surface"]) >= 4.5, (
        theme,
        "accent",
    )
    series = [colors[f"s{i}"] for i in range(1, 9)]
    assert len(set(series)) == 8, theme
    for index, hex_color in enumerate(series, start=1):
        assert contrast(hex_color, colors["surface"]) >= 3.0, (
            theme,
            f"s{index}",
            hex_color,
        )


def test_no_brand_red_in_charts_package_or_palette():
    forbidden = ("#b5101d", "#d0303c", "#e34948", "#e66767", "#de2826")
    for path in sorted(PACKAGE.rglob("*")):
        if path.is_file() and path.suffix in {".py", ".css", ".js"}:
            text = path.read_text(encoding="utf-8").lower()
            for red in forbidden:
                assert red not in text, (path.name, red)


def test_the_css_has_no_rule_the_script_never_uses():
    assert "bc-anim" not in CSS


def _block(css: str, selector: str) -> str:
    """The declarations of every rule that ends in `selector`, whitespace folded."""
    found = re.findall(
        r"(?:^|\n)\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", css
    )
    return " ".join(" ".join(body.split()) for body in found)


def test_a_hot_dot_grows_by_a_scale_and_not_by_its_radius():
    assert "transform: scale(1.3);" in _block(CSS, ".bc-dot.bc-hot")
    base = _block(CSS, ".bc-dot")
    assert "transform-box: fill-box;" in base
    assert "transform-origin: center;" in base
    assert "transition: transform 0.12s ease-out;" in base
    assert not re.search(r"(?<![-\w])r:", CSS)


def test_the_growth_of_a_dot_is_not_animated_for_reduced_motion():
    media = CSS[CSS.index("@media (prefers-reduced-motion: reduce)") :]
    inside = media[: media.index("\n}\n") + 3]
    assert "transition: none;" in _block(inside, ".bc-dot")
