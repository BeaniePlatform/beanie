"""Feature and browser E2E tests for #1381 Query, Analysis & Filter UX."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import socket
import threading
import time
import uuid
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.exceptions import PolicyError
from beanie.fields import Link, PydanticObjectId
from beanie.platform.access._policy import Policy
from beanie.platform.access._validate import validate_pipeline
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._analysis import build, parse_steps
from beanie.platform.admin._browse import (
    OPS,
    Condition,
    condition_filter,
    field_ops_map,
    find_field,
    highlight_json,
    ops_for_field,
    parse_condition,
)
from beanie.platform.admin._models import ModelCatalog
from beanie.queries import Frame
from tests.support.database import init_on, server_dsn
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

_REAL_PLAYWRIGHT_CACHE = os.environ.get(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path.home() / ".cache" / "ms-playwright"),
)


class BillingInfo(BaseModel):
    currency: str
    tax_id: str | None = None


class CustomerProfile(BaseModel):
    billing: BillingInfo
    tier: str


class UxCustomer(Document):
    email: str
    profile: CustomerProfile

    class Settings:
        name = "customers"


class UxProduct(Document):
    name: str
    price: Decimal
    stock: int
    active: bool
    sku_uuid: uuid.UUID
    created_at: dt.datetime
    customer_id: PydanticObjectId
    customer_ref: Link[UxCustomer] | None = None

    class Settings:
        name = "products"


class ShippingDestination(BaseModel):
    city: str
    precision_meters: int


class ShippingInfo(BaseModel):
    destination: ShippingDestination


class UxOrder(Document):
    order_no: str
    products: list[Link[UxProduct]]
    shipping: ShippingInfo

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (UxCustomer, UxProduct, UxOrder)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


# ------------------------------------------------ unit: operators & highlight


def test_developer_grade_operator_labels_and_filters() -> None:
    assert list(OPS.values()) == [
        "=",
        "!=",
        ">",
        ">=",
        "<",
        "<=",
        "contains",
        "starts with",
        "exists",
        "is missing",
    ]
    assert Condition("price", "above", "30").label() == "price > 30"
    assert Condition("price", "gte", "30").label() == "price >= 30"
    assert Condition("price", "below", "10").label() == "price < 10"
    assert Condition("price", "lte", "10").label() == "price <= 10"
    assert Condition("name", "is", "tea").label() == "name = tea"
    assert Condition("name", "is_not", "tea").label() == "name != tea"
    assert Condition("name", "starts_with", "co").label() == (
        "name starts with co"
    )

    assert condition_filter(parse_condition("stock|gte|5"), None) == {
        "stock": {"$gte": 5}
    }
    assert condition_filter(parse_condition("stock|lte|10"), None) == {
        "stock": {"$lte": 10}
    }
    assert condition_filter(parse_condition("name|starts_with|a.b"), None) == {
        "name": {"$regex": r"^a\.b", "$options": "i"}
    }


def test_type_dependent_operators_match_schema_types() -> None:
    registry = ModelCatalog.build(MODELS)
    root = registry.views["products"].schema.root

    numeric_ops = (
        "is",
        "is_not",
        "above",
        "gte",
        "below",
        "lte",
        "exists",
        "missing",
    )
    string_ops = (
        "is",
        "is_not",
        "contains",
        "starts_with",
        "exists",
        "missing",
    )
    equality_ops = ("is", "is_not", "exists", "missing")

    assert ops_for_field(find_field(root, "price")) == numeric_ops
    assert ops_for_field(find_field(root, "stock")) == numeric_ops
    assert ops_for_field(find_field(root, "created_at")) == numeric_ops
    assert ops_for_field(find_field(root, "name")) == string_ops
    assert ops_for_field(find_field(root, "active")) == equality_ops
    assert ops_for_field(find_field(root, "customer_id")) == equality_ops
    assert ops_for_field(find_field(root, "sku_uuid")) == equality_ops
    assert ops_for_field(find_field(root, "customer_ref")) == equality_ops
    assert ops_for_field(None) == tuple(OPS.keys())

    mapped = field_ops_map(root)
    assert mapped["price"] == list(numeric_ops)
    assert mapped["name"] == list(string_ops)
    assert mapped["active"] == list(equality_ops)


def test_analysis_build_supports_gte_lte_and_starts_with(
    admin_models: tuple[type[Document], ...],
) -> None:
    registry = ModelCatalog.build(admin_models)
    view = registry.views["products"]
    roots = {"products": view.schema.root}
    steps = parse_steps(
        [
            "filter|stock|gte|5",
            "filter|stock|lte|20",
            "filter|name|starts_with|Pro",
        ]
    )
    built = build(view, steps, roots, registry.views)
    assert built.pipeline[0] == {
        "$match": {
            "$and": [
                {"stock": {"$gte": 5}},
                {"stock": {"$lte": 20}},
                {"name": {"$regex": "^Pro", "$options": "i"}},
            ]
        }
    }
    assert "UxProduct.stock >= 5" in built.python
    assert "UxProduct.stock <= 20" in built.python


def test_highlight_json_marks_all_token_types_and_escapes_html() -> None:
    sample = json.dumps(
        {
            "$match": {
                "title": "<script>alert(1)</script>",
                "count": 42,
                "ratio": 3.14,
                "ok": True,
                "empty": None,
                "owner": {"$oid": "507f1f77bcf86cd799439011"},
                "at": {"$date": "2026-12-21T00:00:00Z"},
            }
        },
        indent=2,
    )
    rendered = str(highlight_json(sample))
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    assert 'class="syn-key"' in rendered
    assert 'class="syn-string"' in rendered
    assert 'class="syn-int"' in rendered
    assert 'class="syn-dec"' in rendered
    assert 'class="syn-bool"' in rendered
    assert 'class="syn-null"' in rendered
    assert 'class="syn-id"' in rendered
    assert 'class="syn-date"' in rendered


# ----------------------------------------------------- HTTP / HTML rendering


async def test_query_page_renders_syntax_highlighted_editor(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    html = (await client.get("/c/products/query?qmode=aggregate")).text
    assert 'id="pipeline"' not in html
    assert 'class="syn-key"' in html
    assert 'class="syn-int"' in html
    assert "data-json-editor" in html
    assert "query-editor-highlight" in html
    assert "style=" not in html


async def test_analysis_page_renders_comboboxes_join_fields_and_field_ops(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    html = (await client.get("/c/products/analysis")).text
    assert "data-combo" in html
    assert "data-join-fields=" in html
    assert "profile.billing.currency" in html
    assert "data-field-ops=" in html
    assert ">&gt;=<" in html or ">&gt;=" in html
    assert ">&lt;=<" in html or ">&lt;=" in html
    assert ">starts with<" in html
    assert ">above<" not in html
    assert ">below<" not in html
    assert ' list="fields"' not in html


# ---------------------------------------------- real Chromium Playwright E2E


async def test_analysis_and_query_ux_in_real_chromium(
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[type[Document], ...],
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _REAL_PLAYWRIGHT_CACHE)
    customer = UxCustomer(
        email="ada@example.com",
        profile=CustomerProfile(
            billing=BillingInfo(currency="USD", tax_id="TX-1"),
            tier="gold",
        ),
    )
    await customer.insert()
    assert customer.id is not None
    await UxProduct(
        name="Alpha Mug",
        price=Decimal("12.50"),
        stock=4,
        active=True,
        sku_uuid=uuid.uuid4(),
        created_at=dt.datetime(2026, 6, 1, tzinfo=dt.UTC),
        customer_id=customer.id,
    ).insert()
    await UxProduct(
        name="Beta Kettle",
        price=Decimal("49.00"),
        stock=15,
        active=False,
        sku_uuid=uuid.uuid4(),
        created_at=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        customer_id=customer.id,
    ).insert()

    sock = socket.socket()
    sock.bind((LOCALHOST, 0))
    port = sock.getsockname()[1]
    sock.close()

    key = "k" * 32
    base_url = f"http://{LOCALHOST}:{port}"
    app = create_admin_app(
        AdminConfig(key=key),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=admin_models,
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

            # 1. Query tab: syntax highlighting on live editor
            await page.goto(f"{base_url}/c/products/query?key={key}")
            await page.goto(f"{base_url}/c/products/query?qmode=aggregate")
            await page.wait_for_load_state("networkidle")
            assert (
                await page.locator(".query-editor-highlight .syn-key").count()
                >= 1
            )
            assert (
                await page.locator(".query-editor-highlight .syn-int").count()
                >= 1
            )
            editor = page.locator("textarea.query-editor")
            await editor.fill('[{"$match": {"active": true}}]')
            assert (
                await page.locator(".query-editor-highlight .syn-bool").count()
                >= 1
            )

            # 2. Analysis tab: Filter -> type-dependent ops + real Add click!
            await page.goto(f"{base_url}/c/products/analysis")
            await page.wait_for_load_state("networkidle")

            await page.locator("details.step-add > summary").click()
            filter_box = page.locator("details.step-kind", has_text="Filter")
            await filter_box.locator("> summary").click()

            # Pick numeric field `price` from custom combobox
            field_input = filter_box.locator('input[name="a1"]')
            await field_input.click()
            await filter_box.locator(
                ".combo-option", has_text="price"
            ).first.click()

            op_select = filter_box.locator('select[name="a2"]')
            numeric_labels = await op_select.locator(
                "option"
            ).all_text_contents()
            assert numeric_labels == [
                "=",
                "!=",
                ">",
                ">=",
                "<",
                "<=",
                "exists",
                "is missing",
            ]

            # Switch to string field `name` -> only string ops
            await field_input.click()
            # Even with `price` already filled in, clicking opens all options!
            assert await filter_box.locator(
                ".combo-option", has_text="name"
            ).is_visible()
            await filter_box.locator(
                ".combo-option", has_text="name"
            ).first.click()
            string_labels = await op_select.locator(
                "option"
            ).all_text_contents()
            assert string_labels == [
                "=",
                "!=",
                "contains",
                "starts with",
                "exists",
                "is missing",
            ]

            # Switch to bool field `active` -> equality ops only
            await field_input.click()
            await filter_box.locator(
                ".combo-option", has_text="active"
            ).first.click()
            bool_labels = await op_select.locator("option").all_text_contents()
            assert bool_labels == ["=", "!=", "exists", "is missing"]

            # Now filter price > 30 and click Add!
            await field_input.click()
            await filter_box.locator(
                ".combo-option", has_text="price"
            ).first.click()
            await op_select.select_option("above")
            await filter_box.locator('input[name="a3"]').fill("30")
            await filter_box.locator('button[type="submit"]').click()
            await page.wait_for_url("**/c/products/analysis?s=filter*")
            await page.wait_for_load_state("networkidle")

            step_texts = await page.locator(".step-card").all_text_contents()
            assert any("price > 30" in text for text in step_texts), step_texts
            table_text = await page.locator(".an-table").inner_text()
            assert "Beta Kettle" in table_text
            assert "Alpha Mug" not in table_text

            # 3. Analysis Join -> Field here stays open when filled, Field there populates dynamically!
            await page.locator("details.step-add > summary").click()
            join_box = page.locator("details.step-kind", has_text="Join")
            await join_box.locator("> summary").click()

            here_input = join_box.locator('input[name="a2"]')
            await here_input.click()
            await join_box.locator(
                ".combo-option", has_text="customer_id"
            ).first.click()
            # Re-open while already filled -> dropdown must still open with all fields
            await here_input.click()
            assert await join_box.locator(
                ".combo-option", has_text="price"
            ).is_visible()
            await join_box.locator(
                ".combo-option", has_text="customer_id"
            ).first.click()

            # Target collection `customers` -> Field there offers customers' fields incl. nested
            there_input = join_box.locator('input[name="a3"]')
            await there_input.click()
            there_options = await join_box.locator(
                '[data-combo-role="join-there"] .combo-option'
            ).all_text_contents()
            assert "_id" in there_options
            assert "email" in there_options
            assert "profile.billing.currency" in there_options
            await join_box.locator(
                '[data-combo-role="join-there"] .combo-option', has_text="_id"
            ).first.click()

            await join_box.locator('button[type="submit"]').click()
            await page.wait_for_url(re.compile(r"join"))
            await page.wait_for_load_state("networkidle")
            step_texts = await page.locator(".step-card").all_text_contents()
            assert any(
                "customers on customer_id = _id" in t for t in step_texts
            )

            # 4. Documents Filter: type-dependent operators + >= operator works
            await page.goto(f"{base_url}/c/products")
            await page.wait_for_load_state("networkidle")
            await page.locator(
                "details.adder > summary", has_text="+ Filter"
            ).click()
            doc_filter = page.locator("details.adder[open] form")
            await doc_filter.locator('input[name="field"]').click()
            await doc_filter.locator(
                ".combo-option", has_text="price"
            ).first.click()
            doc_ops = await doc_filter.locator(
                'select[name="op"] option'
            ).all_text_contents()
            assert doc_ops == [
                "=",
                "!=",
                ">",
                ">=",
                "<",
                "<=",
                "exists",
                "is missing",
            ]
            await doc_filter.locator('select[name="op"]').select_option("gte")
            await doc_filter.locator('input[name="value"]').fill("49")
            await doc_filter.locator('button[type="submit"]').click()
            await page.wait_for_url(re.compile(r"gte"))
            await page.wait_for_load_state("networkidle")
            chip_text = await page.locator(
                ".doc-toolbar .chip"
            ).first.inner_text()
            assert ">=" in chip_text

            await browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=3)

    assert console_errors == []
    assert page_errors == []


# ---------------------------------------------- Batch 2: Link list, combobox, tabs, editor UX


async def test_analysis_loads_list_of_links_without_depth_error(
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[type[Document], ...],
    make_client: Callable[..., Any],
) -> None:
    customer = UxCustomer(
        email="links@example.com",
        profile=CustomerProfile(
            billing=BillingInfo(currency="EUR"),
            tier="silver",
        ),
    )
    await customer.insert()
    assert customer.id is not None
    product = UxProduct(
        name="Link Mug",
        price=Decimal("19.99"),
        stock=8,
        active=True,
        sku_uuid=uuid.uuid4(),
        created_at=dt.datetime(2026, 6, 1, tzinfo=dt.UTC),
        customer_id=customer.id,
    )
    await product.insert()
    order = UxOrder(
        order_no="ORD-9001",
        products=[Link(product.to_ref(), UxProduct)],
        shipping=ShippingInfo(
            destination=ShippingDestination(
                city="Berlin",
                precision_meters=15,
            )
        ),
    )
    await order.insert()

    # Frame pipeline for a model with list[Link[...]] must pass default Policy (depth limit 16)
    pipeline = Frame(UxOrder).get_aggregation_pipeline()
    validate_pipeline(pipeline, Policy())

    # Untrusted deep user pipeline must still be refused at depth limit 16
    deep: dict[str, Any] = {"leaf": 1}
    for _ in range(17):
        deep = {"nest": deep}
    with pytest.raises(PolicyError, match="nested too deep"):
        validate_pipeline([{"$match": deep}], Policy())

    # Analysis page loads with rows and zero depth-limit error
    client = await make_client()
    resp = await client.get("/c/orders/analysis")
    assert resp.status_code == 200
    assert "nested too deep" not in resp.text
    assert "notice-danger" not in resp.text
    assert "ORD-9001" in resp.text


async def test_analysis_result_has_no_duplicate_python_and_python_tab_has_copy(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    result_html = (await client.get("/c/products/analysis")).text
    assert "The same thing in Python" not in result_html
    assert 'id="analysis-python"' not in result_html

    python_html = (await client.get("/c/products/analysis?view=python")).text
    assert 'id="analysis-python"' in python_html
    assert 'data-copy="#analysis-python"' in python_html


async def test_batch2_combobox_python_copy_and_code_editor_ux_in_chromium(
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[type[Document], ...],
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _REAL_PLAYWRIGHT_CACHE)
    customer = UxCustomer(
        email="ux2@example.com",
        profile=CustomerProfile(
            billing=BillingInfo(currency="USD"),
            tier="gold",
        ),
    )
    await customer.insert()
    assert customer.id is not None
    product = UxProduct(
        name="UX Kettle",
        price=Decimal("25.00"),
        stock=3,
        active=True,
        sku_uuid=uuid.uuid4(),
        created_at=dt.datetime(2026, 7, 1, tzinfo=dt.UTC),
        customer_id=customer.id,
    )
    await product.insert()
    await UxOrder(
        order_no="ORD-UX-1",
        products=[Link(product.to_ref(), UxProduct)],
        shipping=ShippingInfo(
            destination=ShippingDestination(
                city="Prague",
                precision_meters=10,
            )
        ),
    ).insert()

    sock = socket.socket()
    sock.bind((LOCALHOST, 0))
    port = sock.getsockname()[1]
    sock.close()

    key = "k" * 32
    base_url = f"http://{LOCALHOST}:{port}"
    app = create_admin_app(
        AdminConfig(key=key),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=admin_models,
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

            # 1. + Filter combobox dropdown width & non-truncation on long nested paths
            await page.goto(f"{base_url}/c/orders?key={key}")
            await page.wait_for_load_state("networkidle")
            await page.locator(
                "details.adder > summary", has_text="+ Filter"
            ).click()
            doc_filter = page.locator("details.adder[open] form")
            field_input = doc_filter.locator('input[name="field"]')
            await field_input.click()
            await field_input.fill("shipping")

            combo_list = doc_filter.locator(".combo-list")
            assert await combo_list.is_visible()
            input_box = await field_input.bounding_box()
            list_box = await combo_list.bounding_box()
            assert input_box is not None
            assert list_box is not None
            # Directly below Field input and left-aligned
            assert list_box["y"] >= input_box["y"] + input_box["height"] - 1
            assert abs(list_box["x"] - input_box["x"]) <= 2
            # Wide enough that shipping.destination.precision_meters is not truncated
            deep_opt = doc_filter.locator(
                ".combo-option",
                has_text="shipping.destination.precision_meters",
            )
            assert await deep_opt.is_visible()
            overflows = await deep_opt.evaluate(
                "el => el.scrollWidth > el.clientWidth + 1"
            )
            assert not overflows, (
                "long nested field path should not be truncated"
            )

            # 2. Analysis Result tab has no duplicate Python card; Python tab has Copy button
            await page.goto(f"{base_url}/c/orders/analysis")
            await page.wait_for_load_state("networkidle")
            assert await page.locator(".notice-danger").count() == 0
            assert await page.locator("#analysis-python").count() == 0
            assert "ORD-UX-1" in await page.locator(".an-table").inner_text()

            await page.locator(".an-tabs a.tab", has_text="Python").click()
            await page.locator("#analysis-python").wait_for(state="visible")
            copy_btn = page.locator('button[data-copy="#analysis-python"]')
            assert await copy_btn.is_visible()

            # 3. /query Database query: smart auto-indent + Tab/Shift+Tab + $m autocomplete
            await page.goto(f"{base_url}/query?qmode=aggregate")
            await page.wait_for_load_state("networkidle")
            editor = page.locator("textarea.query-editor")
            await editor.click()

            # 3a. Enter preserves 2-space indent after '  {"$limit": 20},'
            await editor.fill('{\n  {"$limit": 20},')
            await editor.press("End")
            await editor.press("Enter")
            val_after_enter = await editor.input_value()
            assert val_after_enter == '{\n  {"$limit": 20},\n  ', repr(
                val_after_enter
            )

            # 3b. Enter after '{"pipeline": [' adds +2 spaces
            await editor.fill('{"pipeline": [')
            await editor.press("End")
            await editor.press("Enter")
            val_after_bracket = await editor.input_value()
            assert val_after_bracket == '{"pipeline": [\n  ', repr(
                val_after_bracket
            )

            # 3c. Enter between {} puts closing brace on new line with cursor indented in between
            await editor.fill("  {}")
            await editor.evaluate("el => el.setSelectionRange(3, 3)")
            await editor.press("Enter")
            val_between = await editor.input_value()
            assert val_between == "  {\n    \n  }", repr(val_between)

            # 3d. Tab inserts 2 spaces, Shift+Tab dedents 2 spaces
            await editor.fill("x")
            await editor.evaluate("el => el.setSelectionRange(0, 0)")
            await editor.press("Tab")
            assert await editor.input_value() == "  x"
            await editor.press("Shift+Tab")
            assert await editor.input_value() == "x"

            # 3e. Typing $m in /query opens autocomplete popup with $match
            await editor.fill("")
            await editor.type("$m")
            ac_menu = page.locator(".ac-menu")
            assert await ac_menu.is_visible()
            ac_items = await ac_menu.locator(".ac-option").all_text_contents()
            assert any("$match" in item for item in ac_items), ac_items

            await browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=3)

    assert console_errors == []
    assert page_errors == []
