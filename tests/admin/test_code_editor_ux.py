"""Feature and real Chromium E2E tests for #1384/#1385 code editor UX."""

from __future__ import annotations

import datetime as dt
import html as html_lib
import json
import os
import re
import socket
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import NotebookMode, RunMode
from beanie.fields import Link, Sensitive
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._browse import highlight_python
from tests.support.admin import KEY, open_admin_client
from tests.support.database import init_on, server_dsn
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

_REAL_PLAYWRIGHT_CACHE = os.environ.get(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path.home() / ".cache" / "ms-playwright"),
)


class GeoPoint(BaseModel):
    lat: float
    lng: float


class ShippingDestination(BaseModel):
    city: str
    country: str
    geo: GeoPoint


class ShippingAddress(BaseModel):
    city: str
    country: str
    destination: ShippingDestination | None = None


class OrderLine(BaseModel):
    sku: str
    quantity: int


class Customer(Document):
    email: str
    tier: str = "standard"

    class Settings:
        name = "customers"


class Product(Document):
    name: str
    stock: int = 0

    class Settings:
        name = "products"


class Order(Document):
    price: Decimal
    total: float = 0.0
    status: str
    customer: str
    placed_at: dt.datetime = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    shipping: ShippingAddress
    lines: list[OrderLine] = []
    items: list[Link[Product]] = []
    payment_token: Sensitive[str] = "tok_secret"

    class Settings:
        name = "orders"
        use_soft_delete = True


MODELS: tuple[type[Document], ...] = (Order, Customer, Product)


@pytest.fixture
async def editor_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


# ------------------------------------------------ unit: Python highlighter


def test_highlight_python_marks_tokens_and_escapes_html() -> None:
    sample = (
        "from beanie import agg\n"
        "# fetch <script>alert(1)</script> orders\n"
        "async def run():\n"
        '    rows = await Order.find(Order.price > 12.5, Order.status == "paid").limit(5).to_list()\n'
        "    return True, False, None\n"
    )
    rendered = str(highlight_python(sample))
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    assert 'class="syn-kw"' in rendered
    assert 'class="syn-comment"' in rendered
    assert 'class="syn-string"' in rendered
    assert 'class="syn-fn"' in rendered
    assert 'class="syn-class"' in rendered
    assert 'class="syn-int"' in rendered
    assert 'class="syn-dec"' in rendered
    assert 'class="syn-bool"' in rendered
    assert 'class="syn-null"' in rendered


# ----------------------------------------------------- HTTP / HTML rendering


async def test_notebook_query_and_analysis_render_editor_metadata_without_inline_styles(
    scratch_db: AsyncDatabase[Any],
    editor_models: tuple[type[Document], ...],
    tmp_path: Path,
) -> None:
    config = AdminConfig(
        run=RunMode.LOCAL,
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path),
    )
    async with open_admin_client(
        scratch_db, config, models=editor_models
    ) as client:
        opened = await client.get("/notebook")
        assert opened.status_code == 303
        nb_html = (await client.get(opened.headers["location"])).text
        assert "data-completions=" in nb_html
        assert 'data-code-editor="python"' in nb_html
        assert "Order" in nb_html
        assert "Customer" in nb_html
        assert "Product" in nb_html
        assert "shipping.city" in nb_html
        assert "find_one" in nb_html
        assert "style=" not in nb_html

        query_html = (await client.get("/c/orders/query?qmode=aggregate")).text
        assert "data-completions=" in query_html
        assert "$match" in query_html
        assert "shipping.city" in query_html
        assert "editor-issue" in query_html
        assert "style=" not in query_html

        analysis_html = (
            await client.get("/c/orders/analysis?view=python")
        ).text
        assert 'id="analysis-python"' in analysis_html
        assert 'data-highlight="python"' in analysis_html
        assert 'class="syn-kw"' in analysis_html
        assert "style=" not in analysis_html


# ---------------------------------------------- real Chromium Playwright E2E


async def test_notebook_and_query_code_editors_in_real_chromium(
    scratch_db: AsyncDatabase[Any],
    editor_models: tuple[type[Document], ...],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _REAL_PLAYWRIGHT_CACHE)
    await Order(
        price=Decimal("42.50"),
        status="paid",
        customer="ada@example.com",
        shipping=ShippingAddress(city="Berlin", country="DE"),
    ).insert()

    sock = socket.socket()
    sock.bind((LOCALHOST, 0))
    port = sock.getsockname()[1]
    sock.close()

    key = "k" * 32
    base_url = f"http://{LOCALHOST}:{port}"
    app = create_admin_app(
        AdminConfig(
            run=RunMode.LOCAL,
            key=key,
            notebook=NotebookMode.LOCAL,
            notebook_uri=server_dsn(),
            notebook_folder=str(tmp_path),
        ),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=editor_models,
    )
    config = uvicorn.Config(app, host=LOCALHOST, port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started

    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        async_playwright = pytest.importorskip(
            "playwright.async_api"
        ).async_playwright
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # 1. Notebook: autocomplete + Python syntax highlighting + live issue check
            await page.goto(f"{base_url}/notebook?key={key}")
            await page.wait_for_load_state("networkidle")

            cell = page.locator(".nb-cell").first
            editor = cell.locator("textarea.nb-code")
            menu = cell.locator(".ac-menu")
            highlight = cell.locator(".code-editor-highlight")
            issue = cell.locator(".editor-issue")

            await editor.click()
            await editor.fill("")
            await editor.type("Ord")
            await menu.wait_for(state="visible")
            assert (
                await menu.locator(".ac-option", has_text="Order").count() >= 1
            )

            # Press Enter to accept Order completion
            await editor.press("Enter")
            assert await editor.input_value() == "Order"
            assert await menu.is_hidden()

            # Type "." to inspect model fields & methods
            await editor.type(".")
            await menu.wait_for(state="visible")
            dot_options = await menu.locator(".ac-option").all_text_contents()
            assert any("find" in opt for opt in dot_options), dot_options
            assert any("price" in opt for opt in dot_options), dot_options
            assert any("shipping" in opt for opt in dot_options), dot_options
            await editor.press("Escape")
            assert await menu.is_hidden()

            # Write full Python expression and verify syntax highlighting spans
            await editor.fill(
                'rows = await Order.find(Order.status == "paid").limit(10).to_list()  # ok'
            )
            assert await highlight.locator(".syn-kw").count() >= 1
            assert await highlight.locator(".syn-string").count() >= 1
            assert await highlight.locator(".syn-int").count() >= 1
            assert await highlight.locator(".syn-comment").count() >= 1
            assert await issue.is_hidden()

            # Unclosed paren -> live issue highlight appears, then clears when closed
            await editor.fill("Order.find(")
            await issue.wait_for(state="visible")
            assert "Line 1" in await issue.inner_text()
            assert await highlight.locator(".syn-err-line").count() == 1

            await editor.fill("Order.find()")
            await issue.wait_for(state="hidden")
            assert await highlight.locator(".syn-err-line").count() == 0

            # 2. Query editor: live JSON issue highlight + clearing + MQL autocomplete
            await page.goto(f"{base_url}/c/orders/query?qmode=aggregate")
            await page.wait_for_load_state("networkidle")

            q_editor = page.locator("textarea.query-editor")
            q_highlight = page.locator(".query-editor-highlight")
            q_issue = page.locator(".query-card .editor-issue")
            q_menu = page.locator(".query-editor-wrap .ac-menu")

            # Broken JSON -> live issue highlight with Line error
            await q_editor.fill('{"collection": "orders",')
            await q_issue.wait_for(state="visible")
            assert "Line 1" in await q_issue.inner_text()
            assert await q_highlight.locator(".syn-err-line").count() == 1

            # Fix JSON -> clears issue and renders syntax spans
            valid_query = json.dumps(
                {"collection": "orders", "pipeline": [{"$limit": 5}]},
                indent=2,
            )
            await q_editor.fill(valid_query)
            await q_issue.wait_for(state="hidden")
            assert await q_highlight.locator(".syn-err-line").count() == 0
            assert await q_highlight.locator(".syn-key").count() >= 1
            assert await q_highlight.locator(".syn-int").count() >= 1

            # MQL operator autocomplete when typing "$m
            await q_editor.click()
            await q_editor.fill("")
            await q_editor.type('{"$m')
            await q_menu.wait_for(state="visible")
            assert (
                await q_menu.locator(".ac-option", has_text="$match").count()
                >= 1
            )

            # 3. Analysis page: Python code block has syntax highlighting
            await page.goto(f"{base_url}/c/orders/analysis?view=python")
            await page.wait_for_load_state("networkidle")
            assert await page.locator("#analysis-python .syn-kw").count() >= 1

            await browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=3)

    assert console_errors == []
    assert page_errors == []


# ----------------------------------------- #1396: IDE-grade completions & UX


def _extract_completions_by_context(
    page_html: str,
) -> dict[str, dict[str, Any]]:
    """Extract `{context: parsed_data_completions}` from rendered HTML."""
    found: dict[str, dict[str, Any]] = {}
    pattern = re.compile(
        r'data-code-context="([^"]+)"[^>]*data-completions="([^"]+)"'
        r'|data-completions="([^"]+)"[^>]*data-code-context="([^"]+)"'
    )
    for match in pattern.finditer(page_html):
        if match.group(1) is not None:
            ctx, raw = match.group(1), match.group(2)
        else:
            raw, ctx = match.group(3), match.group(4)
        found[ctx] = json.loads(html_lib.unescape(raw))
    return found


def _extract_first_completions(page_html: str) -> dict[str, Any]:
    match = re.search(r'data-completions="([^"]+)"', page_html)
    assert match is not None, "data-completions attribute not found"
    return json.loads(html_lib.unescape(match.group(1)))


async def test_rich_structured_completions_payloads_across_all_contexts(
    scratch_db: AsyncDatabase[Any],
    editor_models: tuple[type[Document], ...],
    tmp_path: Path,
) -> None:
    config = AdminConfig(
        run=RunMode.LOCAL,
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path),
    )
    async with open_admin_client(
        scratch_db, config, models=editor_models
    ) as client:
        # 1. Query -> Find context
        find_html = (await client.get("/c/orders/query?qmode=find")).text
        find_map = _extract_completions_by_context(find_html)
        assert "find" in find_map
        find_data = find_map["find"]
        find_fields = {item["label"]: item for item in find_data["fields"]}
        for path in (
            "shipping.destination.geo.lat",
            "lines.quantity",
            "total",
            "placed_at",
            "status",
            "items",
        ):
            assert path in find_fields, path
            assert find_fields[path]["kind"] == "field"
            assert find_fields[path]["detail"], path
        assert find_fields["total"]["detail"] == "float"
        assert find_fields["placed_at"]["detail"] == "datetime"
        assert find_fields["status"]["detail"] == "string"
        assert find_fields["items"]["detail"] == "list[Link]"

        find_ops = {item["label"]: item for item in find_data["operators"]}
        for op in (
            "$eq",
            "$ne",
            "$gt",
            "$gte",
            "$lt",
            "$lte",
            "$in",
            "$nin",
            "$exists",
            "$regex",
            "$and",
            "$or",
            "$nor",
            "$not",
            "$elemMatch",
            "$size",
            "$type",
        ):
            assert op in find_ops, op
            assert find_ops[op]["kind"] == "op"
            assert find_ops[op]["detail"], op

        # 2. Query -> Update context (both Filter=find and Update=update)
        update_html = (await client.get("/c/orders/query?qmode=update")).text
        update_map = _extract_completions_by_context(update_html)
        assert "find" in update_map
        assert "update" in update_map
        upd_data = update_map["update"]
        upd_ops = {item["label"]: item for item in upd_data["operators"]}
        for op in (
            "$set",
            "$unset",
            "$inc",
            "$mul",
            "$min",
            "$max",
            "$rename",
            "$push",
            "$pull",
            "$addToSet",
            "$pop",
            "$currentDate",
        ):
            assert op in upd_ops, op
            assert upd_ops[op]["kind"] == "update"
            assert upd_ops[op]["detail"], op

        upd_fields = {item["label"]: item for item in upd_data["fields"]}
        assert "status" in upd_fields
        assert "total" in upd_fields
        assert upd_fields["status"]["kind"] == "field"
        assert upd_fields["status"]["detail"] == "string"
        assert "_id" not in upd_fields
        assert "_deleted_at" not in upd_fields
        assert "payment_token" not in upd_fields

        # 3. Query -> Aggregate context
        agg_html = (await client.get("/c/orders/query?qmode=aggregate")).text
        agg_map = _extract_completions_by_context(agg_html)
        assert "aggregate" in agg_map
        agg_data = agg_map["aggregate"]
        stages = {item["label"]: item for item in agg_data["stages"]}
        for st in (
            "$match",
            "$group",
            "$sort",
            "$limit",
            "$skip",
            "$project",
            "$addFields",
            "$set",
            "$unset",
            "$unwind",
            "$lookup",
            "$count",
            "$facet",
            "$bucket",
            "$sortByCount",
            "$replaceRoot",
        ):
            assert st in stages, st
            assert stages[st]["kind"] == "stage"
            assert stages[st]["detail"], st

        accs = {item["label"]: item for item in agg_data["accumulators"]}
        for acc in (
            "$sum",
            "$avg",
            "$min",
            "$max",
            "$first",
            "$last",
            "$push",
            "$addToSet",
        ):
            assert acc in accs, acc
            assert accs[acc]["kind"] == "acc"
            assert accs[acc]["detail"], acc

        exprs = {item["label"]: item for item in agg_data["expressions"]}
        for ex in (
            "$cond",
            "$ifNull",
            "$concat",
            "$dateToString",
            "$filter",
            "$map",
            "$size",
        ):
            assert ex in exprs, ex
            assert exprs[ex]["kind"] == "expr"
            assert exprs[ex]["detail"], ex

        agg_fields = {item["label"]: item for item in agg_data["fields"]}
        agg_refs = {item["label"]: item for item in agg_data["field_refs"]}
        assert "status" in agg_fields
        assert "$status" in agg_refs
        assert agg_refs["$status"]["kind"] == "field"
        assert agg_refs["$status"]["detail"] == "string"

        # 4. Notebook -> Python context
        opened = await client.get("/notebook")
        assert opened.status_code == 303
        nb_html = (await client.get(opened.headers["location"])).text
        assert 'data-code-context="python"' in nb_html
        nb_data = _extract_first_completions(nb_html)
        assert "Order" in nb_data["models"]
        order_fields = {
            item["label"]: item for item in nb_data["models"]["Order"]
        }
        assert order_fields["status"]["kind"] == "field"
        assert order_fields["status"]["detail"] == "string"
        assert order_fields["total"]["detail"] == "float"

        methods = {item["label"]: item for item in nb_data["model_methods"]}
        for m in ("find", "find_one", "get", "count", "aggregate", "frame"):
            assert m in methods, m
            assert methods[m]["kind"] == "fn"

        agg_helpers = {
            item["label"]: item for item in nb_data["helpers"]["agg"]
        }
        for name in ("Sum", "Avg", "Count", "Min", "Max", "First", "Last"):
            assert name in agg_helpers, name

        chart_helpers = {
            item["label"]: item for item in nb_data["helpers"]["chart"]
        }
        for name in (
            "bar",
            "barh",
            "line",
            "area",
            "scatter",
            "histogram",
            "heatmap",
        ):
            assert name in chart_helpers, name
            assert chart_helpers[name]["kind"] == "fn"
            assert "(" in chart_helpers[name]["detail"], name

        nb_globals = {item["label"]: item for item in nb_data["globals"]}
        assert "Frame" in nb_globals
        assert "client" in nb_globals
        assert "chart" in nb_globals
        assert "agg" in nb_globals

        nb_keywords = {item["label"]: item for item in nb_data["keywords"]}
        for kw in (
            "await",
            "async",
            "for",
            "in",
            "if",
            "else",
            "return",
            "import",
            "from",
        ):
            assert kw in nb_keywords, kw


async def test_ide_completions_and_pair_ergonomics_in_real_chromium(
    scratch_db: AsyncDatabase[Any],
    editor_models: tuple[type[Document], ...],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _REAL_PLAYWRIGHT_CACHE)
    await Order(
        price=Decimal("42.50"),
        total=42.5,
        status="paid",
        customer="ada@example.com",
        shipping=ShippingAddress(
            city="Berlin",
            country="DE",
            destination=ShippingDestination(
                city="Berlin",
                country="DE",
                geo=GeoPoint(lat=52.52, lng=13.405),
            ),
        ),
        lines=[OrderLine(sku="SKU-1", quantity=2)],
    ).insert()

    sock = socket.socket()
    sock.bind((LOCALHOST, 0))
    port = sock.getsockname()[1]
    sock.close()

    key = "k" * 32
    base_url = f"http://{LOCALHOST}:{port}"
    app = create_admin_app(
        AdminConfig(
            run=RunMode.LOCAL,
            key=key,
            notebook=NotebookMode.LOCAL,
            notebook_uri=server_dsn(),
            notebook_folder=str(tmp_path),
        ),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=editor_models,
    )
    config = uvicorn.Config(app, host=LOCALHOST, port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started

    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        async_playwright = pytest.importorskip(
            "playwright.async_api"
        ).async_playwright
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # 1. Query -> Find: Ctrl+Space shows schema fields with type badges + query operators ($gte)
            await page.goto(f"{base_url}/c/orders/query?qmode=find&key={key}")
            await page.wait_for_load_state("networkidle")
            find_editor = page.locator("textarea.query-editor")
            find_menu = page.locator(".query-editor-wrap .ac-menu")

            await find_editor.click()
            await find_editor.fill("{}")
            await find_editor.evaluate("el => el.setSelectionRange(1, 1)")
            await find_editor.press("Control+Space")
            await find_menu.wait_for(state="visible")

            status_opt = find_menu.locator(
                ".ac-option", has_text="status"
            ).first
            assert await status_opt.is_visible()
            assert await status_opt.locator(".ac-kind").inner_text() == "field"
            assert (
                await status_opt.locator(".ac-detail").inner_text() == "string"
            )

            gte_opt = find_menu.locator(".ac-option", has_text="$gte").first
            assert await gte_opt.count() >= 1
            assert await gte_opt.locator(".ac-kind").inner_text() == "op"

            # Escape closes the popup
            await find_editor.press("Escape")
            assert await find_menu.is_hidden()

            # 2. Auto-closing { -> {}, smart skip-over on }, Backspace pair delete
            await find_editor.fill("")
            await find_editor.type("{")
            assert await find_editor.input_value() == "{}"
            pos = await find_editor.evaluate("el => el.selectionStart")
            assert pos == 1

            # Smart skip-over on } does NOT double it
            await find_editor.type("}")
            assert await find_editor.input_value() == "{}"
            pos_after = await find_editor.evaluate("el => el.selectionStart")
            assert pos_after == 2

            # Backspace inside empty {} deletes both characters
            await find_editor.fill("")
            await find_editor.type("{")
            assert await find_editor.input_value() == "{}"
            await find_editor.press("Backspace")
            assert await find_editor.input_value() == ""

            # Also [ -> [] and " -> "" with skip-over
            await find_editor.type("[")
            assert await find_editor.input_value() == "[]"
            await find_editor.press("Backspace")
            assert await find_editor.input_value() == ""

            await find_editor.type('"')
            assert await find_editor.input_value() == '""'
            await find_editor.type('"')
            assert await find_editor.input_value() == '""'
            assert (await find_editor.evaluate("el => el.selectionStart")) == 2

            # 3. Query -> Update: $set with update badge, and inside {"$set": {" writable fields only
            await page.goto(f"{base_url}/c/orders/query?qmode=update")
            await page.wait_for_load_state("networkidle")
            upd_wrap = page.locator('[data-code-context="update"]')
            upd_editor = upd_wrap.locator("textarea.query-editor")
            upd_menu = upd_wrap.locator(".ac-menu")

            await upd_editor.click()
            await upd_editor.fill("")
            await upd_editor.type('{"$s')
            await upd_menu.wait_for(state="visible")
            set_opt = upd_menu.locator(".ac-option", has_text="$set").first
            assert await set_opt.is_visible()
            assert await set_opt.locator(".ac-kind").inner_text() == "update"
            await upd_editor.press("Escape")

            # Inside {"$set": {" -> writable fields only (no _id, no _deleted_at, no payment_token)
            await upd_editor.fill('{"$set": {""}}')
            await upd_editor.evaluate("el => el.setSelectionRange(11, 11)")
            await upd_editor.press("Control+Space")
            await upd_menu.wait_for(state="visible")
            upd_labels = await upd_menu.locator(
                ".ac-option .ac-label"
            ).all_text_contents()
            assert "status" in upd_labels, upd_labels
            assert "total" in upd_labels, upd_labels
            assert "_id" not in upd_labels, upd_labels
            assert "_deleted_at" not in upd_labels, upd_labels
            assert "payment_token" not in upd_labels, upd_labels

            # 4. Query -> Aggregate: $match/$group with stage badge + $field refs
            await page.goto(f"{base_url}/c/orders/query?qmode=aggregate")
            await page.wait_for_load_state("networkidle")
            agg_editor = page.locator("textarea.query-editor")
            agg_menu = page.locator(".query-editor-wrap .ac-menu")

            await agg_editor.click()
            await agg_editor.fill("")
            await agg_editor.type('[{"$m')
            await agg_menu.wait_for(state="visible")
            match_opt = agg_menu.locator(".ac-option", has_text="$match").first
            assert await match_opt.is_visible()
            assert await match_opt.locator(".ac-kind").inner_text() == "stage"

            await agg_editor.fill("")
            await agg_editor.type('[{"$g')
            await agg_menu.wait_for(state="visible")
            group_opt = agg_menu.locator(".ac-option", has_text="$group").first
            assert await group_opt.is_visible()
            assert await group_opt.locator(".ac-kind").inner_text() == "stage"

            # $field reference completion
            await agg_editor.fill('[{"$group": {"_id": "$st"}}]')
            await agg_editor.evaluate("el => el.setSelectionRange(24, 24)")
            await agg_editor.press("Control+Space")
            await agg_menu.wait_for(state="visible")
            ref_opt = agg_menu.locator(".ac-option", has_text="$status").first
            assert await ref_opt.is_visible()
            assert await ref_opt.locator(".ac-kind").inner_text() == "field"

            # 5. Notebook: chart. suggests all 7 chart functions with signature hints
            await page.goto(f"{base_url}/notebook")
            await page.wait_for_load_state("networkidle")
            cell = page.locator(".nb-cell").first
            nb_editor = cell.locator("textarea.nb-code")
            nb_menu = cell.locator(".ac-menu")

            await nb_editor.click()
            await nb_editor.fill("")
            await nb_editor.type("chart.")
            await nb_menu.wait_for(state="visible")
            for fn_name in (
                "bar",
                "barh",
                "line",
                "area",
                "scatter",
                "histogram",
                "heatmap",
            ):
                fn_opt = nb_menu.locator(f'.ac-option[data-value="{fn_name}"]')
                assert await fn_opt.count() == 1, fn_name
                detail_text = await fn_opt.locator(".ac-detail").inner_text()
                assert "(" in detail_text, f"{fn_name}: {detail_text}"

            # Auto-closing ( -> () in Python cell
            await nb_editor.press("Escape")
            await nb_editor.fill("chart.bar")
            await nb_editor.press("End")
            await nb_editor.type("(")
            assert await nb_editor.input_value() == "chart.bar()"
            await nb_editor.press("Backspace")
            assert await nb_editor.input_value() == "chart.bar"

            await browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=3)

    assert console_errors == []
    assert page_errors == []
