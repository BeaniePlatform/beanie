"""Unit tests for admin CSS theme tokens, WCAG contrast ratios, and syntax colours."""

from __future__ import annotations

import re
from importlib import resources

import pytest

from beanie.platform.admin._browse import describe
from tests.support.contrast import contrast as _contrast

pytestmark = pytest.mark.unit

CSS = (
    resources.files("beanie.platform.admin") / "static" / "admin.css"
).read_text(encoding="utf-8")
SYNTAX_KINDS = ("key", "string", "int", "dec", "bool", "null", "id", "date")


def _tokens(block: str) -> dict[str, str]:
    return dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\s*;", block))


def _section(opening: str) -> str:
    start = CSS.index(opening)
    return CSS[CSS.index("{", start) + 1 : CSS.index("}", start)]


LIGHT = _tokens(_section(":root {"))
DARK = _tokens(_section(':root[data-theme="dark"]'))
SYSTEM_DARK = _tokens(
    CSS[CSS.index("@media (prefers-color-scheme: dark)") :].split("}")[0]
)


def test_both_themes_name_the_same_tokens() -> None:
    assert LIGHT
    assert set(LIGHT) == set(DARK) | {"dot"}


def test_choosing_the_system_theme_gives_the_same_colours_as_choosing_dark() -> (
    None
):
    assert SYSTEM_DARK == DARK


PAIRS = [
    ("text", "bg"),
    ("text", "surface"),
    ("text-2", "surface"),
    ("muted", "surface"),
    ("muted", "bg"),
    ("muted", "surface-2"),
    ("on-ink", "ink"),
    ("accent", "surface"),
    ("accent", "bg"),
    ("accent", "soft"),
    ("accent-dark", "soft"),
    ("text-2", "border-soft"),
    ("ok-fg", "ok-bg"),
    ("ok-fg", "ok-bg2"),
    ("warn-fg", "warn-bg"),
    ("warn-fg", "warn-bg2"),
    ("danger-fg", "danger-bg"),
    ("danger-fg", "surface"),
    ("info-fg", "info-bg"),
    ("id-fg", "id-bg"),
    ("dec-fg", "dec-bg"),
    ("int-fg", "int-bg"),
    ("date-fg", "date-bg"),
    ("text-2", "neutral-bg"),
    ("ok-fg", "surface"),
]


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("foreground, background", PAIRS)
def test_text_is_readable(
    theme: str, foreground: str, background: str
) -> None:
    colours = LIGHT if theme == "light" else DARK
    ratio = _contrast(colours[foreground], colours[background])
    assert ratio >= 4.5, (
        f"{foreground} on {background} in {theme}: {ratio:.2f}"
    )


def test_chrome_is_monochrome_the_accent_is_the_ink() -> None:
    for colours in (LIGHT, DARK):
        assert colours["accent"] == colours["ink"] == colours["text"]
        assert colours["accent-dark"] == colours["ink"]
    primary = CSS.split(".btn-primary {")[1].split("}")[0]
    assert "--accent" not in primary


def test_the_selection_is_a_soft_neutral_fill() -> None:
    assert LIGHT["soft"] == "#eeeaea"
    assert DARK["soft"] == "#2a2525"


@pytest.mark.parametrize("rule", [".nav-link.active", ".table tr.selected td"])
def test_a_selection_has_no_accent_bar_and_no_border(rule: str) -> None:
    body = _section(rule + " {")
    assert "border" not in body
    assert "box-shadow" not in body
    assert ".table tr.selected td:first-child" not in CSS


UI_PAIRS = [
    ("faint", "surface"),
    ("faint", "bg"),
    ("accent", "surface"),
    ("accent", "bg"),
]


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("foreground, background", UI_PAIRS)
def test_the_edges_of_controls_and_the_focus_ring_are_visible(
    theme: str, foreground: str, background: str
) -> None:
    colours = LIGHT if theme == "light" else DARK
    ratio = _contrast(colours[foreground], colours[background])
    assert ratio >= 3.0, (
        f"{foreground} on {background} in {theme}: {ratio:.2f}"
    )


def test_fields_use_the_visible_edge_colour() -> None:
    assert "var(--faint)" in _section(".input {")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_every_syntax_kind_has_its_own_readable_colour(theme: str) -> None:
    found = LIGHT if theme == "light" else DARK
    colours = [found[f"syn-{kind}"] for kind in SYNTAX_KINDS]
    assert len(set(colours)) == len(colours)
    for kind in SYNTAX_KINDS:
        assert _contrast(found[f"syn-{kind}"], found["surface"]) >= 4.5, kind


def test_the_system_dark_theme_has_the_same_syntax_colours() -> None:
    for kind in SYNTAX_KINDS:
        assert SYSTEM_DARK[f"syn-{kind}"] == DARK[f"syn-{kind}"]


def test_a_bool_is_not_a_number_or_a_string() -> None:
    assert describe(True).kind == "bool"
    assert describe(3).kind == "int"
    assert describe("3").kind == "string"


@pytest.mark.parametrize(
    "rule",
    [
        ".k",
        ".j-key",
        ".doc-key",
        ".cell-string",
        ".cell-int",
        ".cell-dec",
        ".cell-bool",
        ".cell-id",
        ".cell-date",
        ".cell-null",
    ],
)
def test_the_views_use_the_syntax_colours(rule: str) -> None:
    body = re.search(
        rf"(?m)^{re.escape(rule)}(?:,[^{{]*)? \{{([^}}]*)\}}", CSS
    )
    assert body is not None, rule
    assert "var(--syn-" in body.group(1), rule


DATA_COLOURS = {
    "string": ("#0e7c70", "#3fc1b0"),
    "number": ("#3a6db5", "#6f9bdc"),
    "odd": ("#b86e00", "#e0a24a"),
    "null": ("#8a8282", "#7d7575"),
}


@pytest.mark.parametrize("kind", DATA_COLOURS)
def test_the_bars_of_types_use_the_categorical_colours(kind: str) -> None:
    light, dark = DATA_COLOURS[kind]
    assert LIGHT[f"seg-{kind}"] == light
    assert DARK[f"seg-{kind}"] == dark
    assert SYSTEM_DARK[f"seg-{kind}"] == dark


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("kind", ["string", "number", "odd", "null"])
def test_the_data_colours_are_visible_on_the_card(
    theme: str, kind: str
) -> None:
    colours = LIGHT if theme == "light" else DARK
    assert _contrast(colours[f"seg-{kind}"], colours["surface"]) >= 3.0


@pytest.mark.parametrize(
    "rule",
    [".bar-fg", ".query-bar", ".value-fill", ".hist-bar"],
)
def test_the_bars_and_the_line_chart_are_monochrome_ink(rule: str) -> None:
    body = CSS.split(f"\n{rule} {{")[1].split("}")[0]
    assert "var(--accent)" in body
    assert LIGHT["accent"] == LIGHT["ink"]
    assert DARK["accent"] == DARK["ink"]


def test_the_peek_left_border_is_ink() -> None:
    body = CSS.split("\n.peek {")[1].split("}")[0]
    assert "border-left: 3px solid var(--accent);" in body
    assert LIGHT["accent"] == LIGHT["ink"]


def test_strings_are_never_red_and_grey_is_only_for_null() -> None:
    assert ".seg-string { background: var(--seg-string); }" in CSS
    assert ".seg-other { background: var(--seg-null); }" in CSS
    assert ".seg-string { background: var(--accent); }" not in CSS


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize(
    "foreground, background",
    [
        ("accent", "surface"),
        ("accent", "bg"),
        ("accent", "soft"),
        ("text", "soft"),
        ("on-ink", "ink"),
        ("warn-fg", "warn-bg2"),
    ],
)
def test_links_selection_pills_and_focus_ring_are_high_contrast(
    theme: str, foreground: str, background: str
) -> None:
    colours = LIGHT if theme == "light" else DARK
    assert _contrast(colours[foreground], colours[background]) >= 7.0


def test_the_write_mode_pill_is_amber_and_readable() -> None:
    body = _section(".chat-mode-on {")
    assert "var(--warn-bg2)" in body
    assert "var(--warn-fg)" in body
    assert "#fff" not in body


def test_danger_is_the_only_red() -> None:
    reds = {"#c8000f", "#91000f", "#d2706b", "#e6a9a5", "#fdeaea", "#2b1f1f"}
    assert not reds & (set(LIGHT.values()) | set(DARK.values()))


COLOUR = re.compile(r"(?<!&)#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
# The page overlay and the shadows are dark with an alpha, the same in both themes.
ALLOWED_ALPHA = (
    "rgba(0, 0, 0, 0.16)",
    "rgba(0, 0, 0, 0.28)",
    "rgba(20, 28, 24, 0.42)",
)


def test_every_colour_lives_in_the_token_blocks() -> None:
    tokens_end = CSS.index("* {\n  box-sizing")
    rules = CSS[tokens_end:]
    stripped = rules
    for allowed in ALLOWED_ALPHA:
        stripped = stripped.replace(allowed, "")
    stripped = re.sub(r"/\*.*?\*/", "", stripped, flags=re.S)
    stripped = re.sub(r"url\([^)]*\)", "", stripped)
    assert COLOUR.findall(stripped) == []


def test_templates_and_scripts_hardcode_no_colour() -> None:
    root = resources.files("beanie.platform.admin")
    sources = [
        path
        for folder in ("templates", "static")
        for path in (root / folder).iterdir()
        if path.name.endswith((".html", ".js")) and "htmx" not in path.name
    ]
    assert sources
    for path in sources:
        assert COLOUR.findall(path.read_text(encoding="utf-8")) == [], (
            path.name
        )
