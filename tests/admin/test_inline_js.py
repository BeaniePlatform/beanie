"""Feature tests running the admin browser scripts (`inline.js`, `admin.js`) in jsdom.

The scripts in `tests/admin/js` drive the real rendered pages of the panel:
inline editing on document, table, and list views, the soft/permanent delete
window toggle, and the role form collections dropdown mode switch. They need
Node and jsdom (`npm ci` in `tests/admin/js`); without them these tests skip,
unless `BEANIE_REQUIRE_JSDOM=1` is set (as in CI), in which case missing Node
or jsdom fails the test.
"""

from __future__ import annotations

import datetime as dt
import re
import shutil
import subprocess
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import httpx2
import pytest
from bson import Decimal128, ObjectId
from bson.dbref import DBRef
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.fields import Link
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import ActionContext, AdminConfig, ModelAdmin
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
)
from tests.support.database import init_on
from tests.support.process import REPOSITORY
from tests.support.requirements import unmet
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

JS_DIR = Path(__file__).parent / "js"
INLINE_SCRIPT = (
    REPOSITORY / "beanie" / "platform" / "admin" / "static" / "inline.js"
)
ADMIN_SCRIPT = (
    REPOSITORY / "beanie" / "platform" / "admin" / "static" / "admin.js"
)
ADMIN_CSS = (
    REPOSITORY / "beanie" / "platform" / "admin" / "static" / "admin.css"
)
HTMX_SCRIPT = (
    REPOSITORY / "beanie" / "platform" / "admin" / "static" / "htmx.min.js"
)
GONE = dt.datetime(2026, 11, 20, 14, 2, tzinfo=dt.UTC)
PASSWORD = "a long password"


class WindowNote(Document):
    text: str

    class Settings:
        use_soft_delete = True
        name = "dw_notes"


class PickItem(Document):
    name: str

    class Settings:
        name = "pick_items"


def mark_all(context: ActionContext) -> str:
    """Mark the selected items."""
    return f"Marked {len(context.ids)}."


class PickItemAdmin(ModelAdmin):
    actions = [mark_all]


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    n: int
    status: str | None = None
    total: float
    created_at: dt.datetime
    note: str | None = None
    address: dict[str, str]
    items: list[dict[str, Any]]

    class Settings:
        name = "orders"


class PartRow(Document):
    name: str
    phase: Literal["draft", "live", "done"] = "draft"

    class Settings:
        name = "named_parts"


class ReworkOrder(Document):
    n: int
    status: str | None = None
    total: float
    note: str | None = None
    bio: str = ""
    address: dict[str, str]
    optional_tag: str | None = None

    class Settings:
        name = "rework_orders"


class WidgetAuthor(Document):
    name: str

    class Settings:
        name = "widget_authors"


class WidgetItem(Document):
    title: str
    stock: int
    price: Decimal
    published_at: dt.datetime
    author: Link[WidgetAuthor]

    class Settings:
        name = "widget_items"


MODELS: tuple[type[Document], ...] = (
    WindowNote,
    PickItem,
    OrdersRow,
    PartRow,
    ReworkOrder,
    WidgetAuthor,
    WidgetItem,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


def _require_jsdom() -> str:
    node = shutil.which("node")
    jsdom_ok = (JS_DIR / "node_modules" / "jsdom").is_dir()
    if node is None or not jsdom_ok:
        unmet(
            "BEANIE_REQUIRE_JSDOM",
            "needs Node and jsdom (npm ci in tests/admin/js)",
            "BEANIE_REQUIRE_JSDOM=1 but Node or jsdom is missing: "
            "run npm ci in tests/admin/js",
        )
    return node


def _run_js(
    node: str,
    test_script: str,
    *pages: Path,
    target_script: Path,
) -> None:
    done = subprocess.run(
        [
            node,
            str(JS_DIR / test_script),
            *map(str, pages),
            str(target_script),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ALL OK" in done.stdout


def test_node_and_jsdom_are_there_when_the_ci_requires_them() -> None:
    assert _require_jsdom()


@pytest.fixture
async def inline_pages(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    tmp_path: Path,
) -> dict[str, Path]:
    made = await scratch_db["orders"].insert_many(
        [
            {
                "n": n,
                "status": "paid" if n % 2 else "shipped",
                "total": 20.0 * n,
                "created_at": dt.datetime(2026, 11, n + 1, tzinfo=dt.UTC),
                "note": None,
                "address": {"city": "Rome", "zip": "00100"},
                "items": [{"sku": "A", "qty": 1}],
            }
            for n in (1, 2, 3)
        ]
    )
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL)
    )
    wanted = {
        "doc": f"/c/orders/d/{made.inserted_ids[0]}",
        "table": "/c/orders?view=table",
        "list": "/c/orders?view=list",
    }
    files: dict[str, Path] = {}
    for name, path in wanted.items():
        reply = await client.get(path)
        assert reply.status_code == 200, path
        files[name] = tmp_path / f"{name}.html"
        files[name].write_text(reply.text, encoding="utf-8")
    return files


def test_the_document_page_script(inline_pages: dict[str, Path]) -> None:
    node = _require_jsdom()
    _run_js(
        node,
        "inline_test.js",
        inline_pages["doc"],
        target_script=INLINE_SCRIPT,
    )


def test_the_list_and_table_script(inline_pages: dict[str, Path]) -> None:
    node = _require_jsdom()
    _run_js(
        node,
        "inline_list_test.js",
        inline_pages["table"],
        inline_pages["list"],
        target_script=INLINE_SCRIPT,
    )


async def test_the_fields_script(
    scratch_db: AsyncDatabase[Any],
    inline_pages: dict[str, Path],
    make_client: Callable[..., Any],
    tmp_path: Path,
) -> None:
    node = _require_jsdom()
    part = await scratch_db["named_parts"].insert_one(
        {"name": "bolt", "phase": "draft"}
    )
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL)
    )
    reply = await client.get(f"/c/named_parts/d/{part.inserted_id}")
    assert reply.status_code == 200
    named = tmp_path / "named.html"
    named.write_text(reply.text, encoding="utf-8")
    _run_js(
        node,
        "inline_fields_test.js",
        inline_pages["doc"],
        named,
        inline_pages["table"],
        target_script=INLINE_SCRIPT,
    )


async def test_the_delete_window_choice_changes_the_word_and_the_button(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    tmp_path: Path,
) -> None:
    node = _require_jsdom()
    await init_on(scratch_db, WindowNote)
    made = await scratch_db["dw_notes"].insert_many(
        [
            {"text": "live-one", "_deleted_at": None},
            {"text": "live-two", "_deleted_at": None},
            {"text": "gone", "_deleted_at": GONE},
        ]
    )
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        models=[WindowNote],
    )
    ids = "&".join(f"ids={i}" for i in made.inserted_ids)
    reply = await client.get(f"/c/dw_notes/delete?{ids}")
    assert reply.status_code == 200
    page = tmp_path / "window.html"
    page.write_text(reply.text, encoding="utf-8")
    _run_js(node, "delete_window_test.js", page, target_script=ADMIN_SCRIPT)


async def test_the_role_form_dropdown_disables_what_is_not_the_mode_of_the_role(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    tmp_path: Path,
) -> None:
    node = _require_jsdom()
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.create_role(
        AccessRole(
            name="keeper",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("orders"),),
            rights={Right.READ},
        )
    )
    app_client: AdminClient = await make_client(
        AdminConfig(
            run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
        ),
        signed_in=False,
    )
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app_client.app),
        base_url="http://testserver",
        headers={"Host": LOCALHOST},
    ) as root:
        signed = await root.post(
            "/login",
            data={"username": "root", "password": PASSWORD},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
        assert signed.status_code == 303
        root.headers["x-csrf-token"] = csrf_from_html(
            (await root.get("/")).text
        )
        reply = await root.get("/admin/roles/new?role=keeper")
        assert reply.status_code == 200
    page = tmp_path / "role.html"
    page.write_text(reply.text, encoding="utf-8")
    _run_js(node, "role_form_modes_test.js", page, target_script=ADMIN_SCRIPT)


async def _page(client: AdminClient, path: str, into: Path) -> Path:
    reply = await client.get(path)
    assert reply.status_code == 200, path
    into.write_text(reply.text, encoding="utf-8")
    return into


def test_htmx_keeps_no_page_snapshots_in_the_browser(
    inline_pages: dict[str, Path],
) -> None:
    node = _require_jsdom()
    _run_js(
        node,
        "htmx_history_test.js",
        inline_pages["table"],
        target_script=HTMX_SCRIPT,
    )


def test_the_selection_bar_and_the_theme_switch_follow_a_page_swap(
    inline_pages: dict[str, Path],
) -> None:
    node = _require_jsdom()
    _run_js(
        node,
        "admin_pages_test.js",
        inline_pages["doc"],
        inline_pages["table"],
        target_script=ADMIN_SCRIPT,
    )


async def test_the_selected_documents_reach_the_action_form(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    tmp_path: Path,
) -> None:
    node = _require_jsdom()
    await init_on(scratch_db, PickItem)
    await scratch_db["pick_items"].insert_many(
        [{"name": "a"}, {"name": "b"}, {"name": "c"}]
    )
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        models=[PickItem],
        registry={PickItem: PickItemAdmin},
    )
    table = await _page(
        client, "/c/pick_items?view=table", tmp_path / "table.html"
    )
    cards = await _page(
        client, "/c/pick_items?view=list", tmp_path / "list.html"
    )
    _run_js(
        node, "bulk_form_test.js", table, cards, target_script=ADMIN_SCRIPT
    )


def test_saved_edits_settle_and_other_requests_keep_the_changes(
    inline_pages: dict[str, Path],
) -> None:
    node = _require_jsdom()
    _run_js(
        node,
        "inline_guard_test.js",
        inline_pages["table"],
        target_script=INLINE_SCRIPT,
    )


async def test_inline_rework_state_machine_and_ux(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    tmp_path: Path,
) -> None:
    node = _require_jsdom()
    made = await scratch_db["rework_orders"].insert_many(
        [
            {
                "n": 1,
                "status": "paid",
                "total": 20.0,
                "note": None,
                "bio": "line one\nline two",
                "address": {"city": "Rome", "zip": "00100"},
            },
            {
                "n": 2,
                "status": "shipped",
                "total": 40.0,
                "note": None,
                "bio": "second\nmultiline",
                "address": {"city": "Milan", "zip": "20100"},
            },
        ]
    )
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        models=[ReworkOrder],
    )
    doc = await _page(
        client,
        f"/c/rework_orders/d/{made.inserted_ids[0]}",
        tmp_path / "doc.html",
    )
    table = await _page(
        client, "/c/rework_orders?view=table", tmp_path / "table.html"
    )
    cards = await _page(
        client, "/c/rework_orders?view=list", tmp_path / "list.html"
    )
    json_view = await _page(
        client, "/c/rework_orders?view=json", tmp_path / "json.html"
    )
    _run_js(
        node,
        "inline_rework_test.js",
        doc,
        table,
        cards,
        json_view,
        target_script=INLINE_SCRIPT,
    )


def _css_rules(css: str, selector: str) -> str:
    """Return all declaration blocks whose selector list includes ``selector``."""
    cleaned = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    found: list[str] = []
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", cleaned):
        selectors = [s.strip() for s in match.group(1).split(",")]
        if selector in selectors:
            found.append(match.group(2))
    return "\n".join(found)


def test_inline_css_has_sticky_bar_flash_and_dialog_styles() -> None:
    css = ADMIN_CSS.read_text(encoding="utf-8")
    bar_rules = (
        _css_rules(css, ".inline-bar") + "\n" + _css_rules(css, "#inline-bar")
    )
    assert "position: sticky" in bar_rules
    assert "bottom: 12px" in bar_rules
    assert "z-index: 30" in bar_rules

    flash_rules = _css_rules(css, ".saved-flash")
    assert "animation:" in flash_rules or "background:" in flash_rules

    dialog_rules = _css_rules(css, ".inline-dialog")
    assert "max-width:" in dialog_rules or "padding:" in dialog_rules

    toast_rules = _css_rules(css, "#toast-stack")
    assert "position: fixed" in toast_rules
    assert "z-index:" in toast_rules


async def test_inline_typed_widgets_js(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    tmp_path: Path,
) -> None:
    node = _require_jsdom()
    author_id = ObjectId()
    item_id = ObjectId()
    await scratch_db["widget_authors"].insert_one(
        {"_id": author_id, "name": "Ada"}
    )
    await scratch_db["widget_items"].insert_one(
        {
            "_id": item_id,
            "title": "Bolt",
            "stock": 12,
            "price": Decimal128("4.50"),
            "published_at": dt.datetime(2026, 1, 15, 10, 30, 0, tzinfo=dt.UTC),
            "author": DBRef("widget_authors", author_id),
        }
    )
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        models=[WidgetAuthor, WidgetItem],
    )
    doc = await _page(
        client, f"/c/widget_items/d/{item_id}", tmp_path / "widget_doc.html"
    )
    table = await _page(
        client,
        "/c/widget_items?view=table&cols=title&cols=stock&cols=price&cols=published_at&cols=author",
        tmp_path / "widget_table.html",
    )
    cards = await _page(
        client, "/c/widget_items?view=list", tmp_path / "widget_list.html"
    )
    json_view = await _page(
        client, "/c/widget_items?view=json", tmp_path / "widget_json.html"
    )
    _run_js(
        node,
        "inline_widgets_test.js",
        doc,
        table,
        cards,
        json_view,
        target_script=INLINE_SCRIPT,
    )


def test_htmx_before_swap_blocks_non_html_and_protects_csrf() -> None:
    node = _require_jsdom()
    _run_js(
        node,
        "htmx_guard_test.js",
        HTMX_SCRIPT,
        target_script=ADMIN_SCRIPT,
    )


def test_dialog_toast_and_htmx_triggers_survive_close() -> None:
    node = _require_jsdom()
    _run_js(
        node,
        "dialog_toast_test.js",
        HTMX_SCRIPT,
        target_script=ADMIN_SCRIPT,
    )


async def _role_new_page(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    tmp_path: Path,
) -> Path:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    app_client: AdminClient = await make_client(
        AdminConfig(
            run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
        ),
        signed_in=False,
    )
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app_client.app),
        base_url="http://testserver",
        headers={"Host": LOCALHOST},
    ) as root:
        signed = await root.post(
            "/login",
            data={"username": "root", "password": PASSWORD},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
        assert signed.status_code == 303
        root.headers["x-csrf-token"] = csrf_from_html(
            (await root.get("/")).text
        )
        reply = await root.get("/admin/roles/new")
        assert reply.status_code == 200
    page = tmp_path / "role_new.html"
    page.write_text(reply.text, encoding="utf-8")
    return page


async def test_the_role_form_submits_via_htmx_with_csrf_and_keeps_live_preview(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    tmp_path: Path,
) -> None:
    node = _require_jsdom()
    page = await _role_new_page(scratch_db, make_client, tmp_path)
    _run_js(
        node,
        "role_form_submit_test.js",
        page,
        HTMX_SCRIPT,
        target_script=ADMIN_SCRIPT,
    )


async def test_the_role_form_preview_follows_a_tick_made_while_a_preview_is_in_flight(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    tmp_path: Path,
) -> None:
    node = _require_jsdom()
    page = await _role_new_page(scratch_db, make_client, tmp_path)
    _run_js(
        node,
        "role_form_sync_test.js",
        page,
        HTMX_SCRIPT,
        target_script=ADMIN_SCRIPT,
    )


async def test_chat_context_after_settle_does_not_self_refresh_loop(
    inline_pages: dict[str, Path],
    make_client: Callable[..., Any],
    tmp_path: Path,
) -> None:
    node = _require_jsdom()
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL)
    )
    panel_reply = await client.get("/assistant/panel")
    assert panel_reply.status_code == 200
    panel_file = tmp_path / "assistant_panel.html"
    panel_file.write_text(panel_reply.text, encoding="utf-8")
    _run_js(
        node,
        "chat_context_loop_test.js",
        inline_pages["list"],
        panel_file,
        target_script=ADMIN_SCRIPT,
    )
