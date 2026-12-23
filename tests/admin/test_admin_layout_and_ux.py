"""Scenario tests for admin layout, CSP config, CSS token rules, and UI polish."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from importlib import resources
from pathlib import Path

import pytest

from beanie import Document
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    css_rule_declarations,
    open_admin_client,
)
from tests.support.database import init_on, scratch_database, server_dsn

pytestmark = pytest.mark.scenario

CSS = (
    resources.files("beanie.platform.admin") / "static" / "admin.css"
).read_text(encoding="utf-8")
CSS_NO_COMMENTS = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)

SERVER_CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)


class UxArticle(Document):
    """Minimal document model for testing admin layout and schema pages."""

    title: str
    views: int = 0

    class Settings:
        name = "ux_articles"


@pytest.fixture
async def admin_client() -> AsyncIterator[AdminClient]:
    async with scratch_database("ux_layout") as db:
        await init_on(db, UxArticle)
        await UxArticle(title="first", views=42).insert()
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        await accounts.create_user(
            "root", [ADMINISTRATOR.name], password="a long password"
        )
        async with open_admin_client(
            db, SERVER_CONFIG, models=[UxArticle], signed_in=False
        ) as client:
            reply = await client.post(
                "/login",
                data={"username": "root", "password": "a long password"},
                headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
            )
            assert reply.status_code == 303
            page = await client.get("/")
            client.headers["x-csrf-token"] = csrf_from_html(page.text)
            yield client


async def test_htmx_config_disables_inline_indicator_styles_for_csp(
    admin_client: AdminClient,
) -> None:
    html = (await admin_client.get("/")).text
    match = re.search(r'name="htmx-config" content=\'([^\']*)\'', html)
    assert match is not None
    config = json.loads(match.group(1))
    assert config.get("includeIndicatorStyles") is False
    assert ("opacity", "0") in css_rule_declarations(CSS, ".htmx-indicator")
    assert ("opacity", "1") in css_rule_declarations(
        CSS, ".htmx-request .htmx-indicator"
    )
    assert ("opacity", "1") in css_rule_declarations(
        CSS, ".htmx-request.htmx-indicator"
    )


def test_tab_class_resets_native_button_defaults() -> None:
    tab_decls = css_rule_declarations(CSS, ".tab")
    assert ("background", "transparent") in tab_decls
    assert ("border", "0") in tab_decls
    assert ("border-bottom", "2px solid transparent") in tab_decls
    assert tab_decls.index(("border", "0")) < tab_decls.index(
        ("border-bottom", "2px solid transparent")
    )
    assert ("font", "inherit") in tab_decls
    assert ("cursor", "pointer") in tab_decls


async def test_roles_page_head_uses_inline_row_layout(
    admin_client: AdminClient,
) -> None:
    html = (await admin_client.get("/admin/roles")).text
    assert '<div class="page-head page-head-row">' in html


def test_schema_bson_type_labels_do_not_truncate_narrowly() -> None:
    text_decls = css_rule_declarations(CSS, ".schema-types-text")
    assert ("flex-shrink", "0") in text_decls
    min_widths = [val for prop, val in text_decls if prop == "min-width"]
    assert min_widths
    parsed = re.fullmatch(r"(\d+)px", min_widths[-1])
    assert parsed is not None
    assert int(parsed.group(1)) >= 64


def test_notebook_sidebar_wraps_helper_descriptions_and_groups_actions() -> (
    None
):
    ready_decls = css_rule_declarations(CSS, ".nb-ready")
    assert ("white-space", "pre") not in ready_decls
    assert ("white-space", "pre-wrap") in ready_decls or (
        "white-space",
        "normal",
    ) in ready_decls
    assert ("overflow-wrap", "break-word") in ready_decls or (
        "word-break",
        "break-word",
    ) in ready_decls
    actions_decls = css_rule_declarations(CSS, ".nb-actions")
    assert ("display", "flex") in actions_decls
    assert ("flex-wrap", "nowrap") in actions_decls


async def test_notebooks_list_uses_singular_and_plural_cell_count(
    tmp_path: Path,
) -> None:
    nb_config = AdminConfig(
        run=RunMode.LOCAL,
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path),
    )
    async with scratch_database("ux_nb") as db:
        await init_on(db, UxArticle)
        async with open_admin_client(db, nb_config) as client:
            # First GET /notebook auto-creates a notebook (starts with 1 cell)
            opened = await client.get("/notebook")
            assert opened.status_code == 303
            nb_url = opened.headers["location"]

            # View the notebook page: toolbar groups action buttons in .nb-actions
            nb_page = await client.get(nb_url)
            assert nb_page.status_code == 200
            client.headers["x-csrf-token"] = csrf_from_html(nb_page.text)
            assert 'class="nb-actions"' in nb_page.text

            # With 1 cell: must say "1 cell", never "1 cells"
            listing_one = await client.get("/notebook")
            assert listing_one.status_code == 200
            assert "1 cell" in listing_one.text
            assert "1 cells" not in listing_one.text

            # Add a second cell: must say "2 cells"
            added = await client.post(f"{nb_url}/cells", data={"kind": "code"})
            assert added.status_code == 303
            listing_two = (await client.get("/notebook")).text
            assert "2 cells" in listing_two

            # Delete one cell: back to "1 cell", never "1 cells"
            nb_two = (await client.get(nb_url)).text
            delete_urls = re.findall(
                r'action="([^"]+/cells/[^"]+/delete)"', nb_two
            )
            assert len(delete_urls) == 2
            deleted = await client.post(delete_urls[0])
            assert deleted.status_code == 303
            listing_back = (await client.get("/notebook")).text
            assert "1 cell" in listing_back
            assert "1 cells" not in listing_back


def test_indexes_card_does_not_flex_stretch_vertically() -> None:
    indexes_decls = css_rule_declarations(CSS, ".content > .schema-card")
    assert ("flex", "none") in indexes_decls


def test_query_profile_field_input_matches_show_button_width() -> None:
    input_decls = css_rule_declarations(CSS, ".profile-form .input")
    assert ("width", "100%") in input_decls
    assert ("box-sizing", "border-box") in input_decls


def test_inline_edit_pencils_hide_by_default_and_reveal_on_hover_or_touch() -> (
    None
):
    pencil_decls = css_rule_declarations(CSS_NO_COMMENTS, ".inline-pencil")
    assert ("opacity", "0") in pencil_decls
    assert ("transition", "opacity 0.12s") in pencil_decls
    for selector in (
        ".kv:hover > .inline-pencil",
        ".kv:focus-within > .inline-pencil",
        ".j-line:hover > .inline-pencil",
        ".doc-row:hover > .inline-pencil",
        ".table td:hover > .inline-pencil",
    ):
        assert ("opacity", "1") in css_rule_declarations(
            CSS_NO_COMMENTS, selector
        ), selector
    touch_block = re.search(
        r"@media\s*\(hover:\s*none\)\s*\{(.*?)\n\}", CSS_NO_COMMENTS, re.S
    )
    assert touch_block is not None
    assert ("opacity", "1") in css_rule_declarations(
        touch_block.group(1), ".inline-pencil"
    )


async def test_document_card_actions_separate_delete_from_open(
    admin_client: AdminClient,
) -> None:
    html = (await admin_client.get("/c/ux_articles")).text
    head = html.split('class="doc-card-head"')[1].split("</header>")[0]
    assert 'class="doc-actions-sep"' in head
    assert (
        head.index(">Delete<")
        < head.index('class="doc-actions-sep"')
        < head.index(">Duplicate<")
        < head.index(">Open<")
    )


async def test_collection_header_holds_actions_and_merges_toolbar(
    admin_client: AdminClient,
) -> None:
    html = (await admin_client.get("/c/ux_articles")).text
    title_row = html.split('class="title-row"')[1].split('<nav class="tabs"')[
        0
    ]
    assert "Export" in title_row
    assert "New document" in title_row

    assert 'class="filter-bar"' not in html
    assert 'class="data-bar"' not in html
    toolbar = html.split('class="doc-toolbar"')[1].split('id="sel-bar"')[0]
    for control in ("+ Filter", "Raw filter", "+ Sort", "Previous", "Next"):
        assert control in toolbar
    assert 'class="seg"' in toolbar

    toolbar_decls = css_rule_declarations(CSS_NO_COMMENTS, ".doc-toolbar")
    assert ("display", "flex") in toolbar_decls
    assert ("flex-wrap", "wrap") in toolbar_decls


async def test_navigation_removes_duplicate_assistant_and_database_query(
    admin_client: AdminClient,
) -> None:
    html = (await admin_client.get("/")).text
    sidebar = html.split('class="sidebar"')[1].split("</nav>")[0]
    assert ">Assistant<" not in sidebar
    assert "data-chat-toggle" not in sidebar
    assert ">Database query<" not in sidebar
    assert ">Query<" not in sidebar


def test_syntax_highlighting_tones_down_keys_and_distinguishes_numbers() -> (
    None
):
    light_block = CSS[
        CSS.index(":root {") : CSS.index("}", CSS.index(":root {"))
    ]
    dark_start = CSS.index(':root[data-theme="dark"]')
    dark_block = CSS[dark_start : CSS.index("}", dark_start)]
    light = dict(
        re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\s*;", light_block)
    )
    dark = dict(
        re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\s*;", dark_block)
    )

    def _saturation_span(hex_color: str) -> int:
        r = int(hex_color[1:3], 16)
        g = int(hex_color[3:5], 16)
        b = int(hex_color[5:7], 16)
        return max(r, g, b) - min(r, g, b)

    assert _saturation_span(light["syn-key"]) <= 16
    assert _saturation_span(dark["syn-key"]) <= 16
    assert light["syn-int"] != light["syn-dec"]
    assert dark["syn-int"] != dark["syn-dec"]
    assert _saturation_span(light["syn-int"]) >= 40
    assert _saturation_span(dark["syn-int"]) >= 40
    assert _saturation_span(light["syn-dec"]) >= 40
    assert _saturation_span(dark["syn-dec"]) >= 40


def test_sidebar_has_bottom_clearance_for_hidden_collection_note() -> None:
    sidebar_decls = css_rule_declarations(CSS, ".sidebar")
    paddings = [val for prop, val in sidebar_decls if prop == "padding"]
    assert paddings
    parts = paddings[-1].split()
    bottom = parts[2] if len(parts) >= 3 else parts[0]
    match = re.fullmatch(r"(\d+)px", bottom)
    assert match is not None
    assert int(match.group(1)) >= 40


def test_schema_field_column_prevents_mid_word_line_breaks() -> None:
    field_decls = css_rule_declarations(
        CSS_NO_COMMENTS, ".schema-row > .mono:first-child"
    )
    assert ("overflow-wrap", "anywhere") not in field_decls
    assert ("word-break", "break-all") not in field_decls
    assert ("white-space", "nowrap") in field_decls
    assert ("overflow-wrap", "normal") in field_decls
    assert ("word-break", "normal") in field_decls
    row_decls = css_rule_declarations(CSS_NO_COMMENTS, ".schema-row")
    cols = [val for prop, val in row_decls if prop == "grid-template-columns"]
    assert cols
    min_match = re.search(r"minmax\((\d+)px,", cols[-1])
    assert min_match is not None
    assert int(min_match.group(1)) >= 240


async def test_collection_tabs_omit_statistics_tab(
    admin_client: AdminClient,
) -> None:
    html = (await admin_client.get("/c/ux_articles")).text
    tabs = html.split('<nav class="tabs"')[1].split("</nav>")[0]
    assert ">Documents<" in tabs
    assert ">Schema<" in tabs
    assert ">Indexes<" in tabs
    assert ">Aggregation<" in tabs
    assert ">Query<" not in tabs
    assert ">Statistics<" not in tabs
    assert "/stats" not in tabs


async def test_topbar_theme_toggle_uses_sun_and_moon_svgs(
    admin_client: AdminClient,
) -> None:
    html = (await admin_client.get("/")).text
    match = re.search(
        r'<button[^>]*id="theme-toggle"[^>]*>(.*?)</button>', html, re.S
    )
    assert match is not None
    tag = match.group(0)
    body = match.group(1)
    assert 'aria-label="Toggle theme"' in tag
    assert 'title="Switch theme"' in tag
    assert "Theme" not in body
    assert 'class="theme-icon theme-icon-moon"' in body
    assert 'class="theme-icon theme-icon-sun"' in body
    assert ("display", "none") in css_rule_declarations(
        CSS_NO_COMMENTS, ".theme-icon-sun"
    )
    assert ("display", "block") in css_rule_declarations(
        CSS_NO_COMMENTS, ".theme-icon-moon"
    )
    assert ("display", "none") in css_rule_declarations(
        CSS_NO_COMMENTS, ':root[data-theme="dark"] .theme-icon-moon'
    )
    assert ("display", "block") in css_rule_declarations(
        CSS_NO_COMMENTS, ':root[data-theme="dark"] .theme-icon-sun'
    )


async def test_hidden_collection_note_lives_in_collections_info_popover_not_sidebar_bottom(
    admin_client: AdminClient,
) -> None:
    html = (await admin_client.get("/")).text
    sidebar = html.split('class="sidebar"')[1].split("</nav>")[0]
    assert 'class="nav-note"' not in sidebar
    assert 'class="nav-info"' in sidebar
    assert 'class="nav-info-btn"' in sidebar
    assert 'class="nav-info-pop"' in sidebar
    assert "_beanie_admin" in sidebar
    assert sidebar.index('class="nav-info"') < sidebar.index(
        'data-group="Tools"'
    )
