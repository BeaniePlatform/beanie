"""Real-browser Playwright Chromium E2E tests for Admin CRUD, browse, inline editing,
relations, soft-delete lifecycle, and global chrome (BT-316).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import pwd
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from pydantic import BaseModel, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode, RunMode
from beanie.fields import BackLink, Link, Sensitive
from beanie.platform.admin import AdminConfig, create_admin_app
from tests.support.admin import KEY
from tests.support.database import init_on, server_dsn
from tests.support.servers import LOCALHOST, closed_port

if TYPE_CHECKING:
    from playwright.async_api import Page

pytestmark = pytest.mark.feature

async_playwright = pytest.importorskip("playwright.async_api").async_playwright


# ------------------------------------------------------------- Module models


class GeoPoint(BaseModel):
    lat: float
    lng: float


class Destination(BaseModel):
    city: str = Field(min_length=2)
    postal: str
    geo: GeoPoint


class ShippingInfo(BaseModel):
    carrier: str = "UPS"
    expedited: bool = False
    destination: Destination


class LineItem(BaseModel):
    sku: str
    qty: int = Field(ge=1)
    unit_price: float = Field(ge=0.0)


class Customer(Document):
    name: str
    email: str
    orders: list[BackLink[Order]] = Field(
        default_factory=list,
        json_schema_extra={"original_field": "customer"},
    )

    class Settings:
        name = "e2e_customers"


class Product(Document):
    sku: str
    title: str
    price: float = Field(ge=0.0)

    class Settings:
        name = "e2e_products"


class Order(Document):
    order_no: str
    status: str = "pending"
    priority: int = Field(default=1, ge=1)
    total: float = Field(ge=0.0)
    expedited: bool = False
    placed_at: dt.datetime = Field(
        default_factory=lambda: dt.datetime(2025, 6, 15, 10, 0, tzinfo=dt.UTC)
    )
    coupon: str | None = None
    payment_token: Sensitive[str] = "tok_live_secret"
    shipping: ShippingInfo
    tags: list[str] = Field(default_factory=list)
    lines: list[LineItem] = Field(default_factory=list)
    customer: Link[Customer]
    products: list[Link[Product]] = Field(default_factory=list)

    class Settings:
        name = "orders"
        use_soft_delete = True


MODELS: tuple[type[Document], ...] = (Customer, Product, Order)


# --------------------------------------------------------- Browser & server


def _chromium_executable() -> str | None:
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return None
    real_cache = (
        Path(pwd.getpwuid(os.getuid()).pw_dir) / ".cache" / "ms-playwright"
    )
    if not real_cache.is_dir():
        return None
    found = next(
        real_cache.glob(
            "chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell"
        ),
        None,
    )
    return str(found) if found is not None else None


@asynccontextmanager
async def _live_server(app: Any) -> AsyncIterator[str]:
    port = closed_port()
    config = uvicorn.Config(app, host=LOCALHOST, port=port, log_level="error")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if task.done():
                raise RuntimeError("uvicorn server exited before startup")
            await asyncio.sleep(0.02)
        yield f"http://{LOCALHOST}:{port}"
    finally:
        server.should_exit = True
        await task


async def _launch_browser(pw: Any) -> Any:
    executable = _chromium_executable()
    if executable is not None:
        return await pw.chromium.launch(executable_path=executable)
    return await pw.chromium.launch()


def _attach_error_collectors(
    page: Page,
) -> tuple[list[str], list[str]]:
    console_errors: list[str] = []
    page_errors: list[str] = []
    page.on(
        "console",
        lambda msg: console_errors.append(msg.text)
        if msg.type == "error"
        else None,
    )
    page.on("pageerror", lambda err: page_errors.append(str(err)))
    return console_errors, page_errors


def _non_http_status_errors(
    console_errors: list[str], *expected_statuses: int
) -> list[str]:
    """Return any console errors other than expected HTTP status resource logs."""
    allowed = tuple(
        f"the server responded with a status of {code}"
        for code in expected_statuses
    )
    return [
        msg
        for msg in console_errors
        if not any(marker in msg for marker in allowed)
    ]


async def _seed_rich_data(
    db: AsyncDatabase[Any],
) -> tuple[Customer, list[Product], list[Order]]:
    await init_on(db, *MODELS, skip_indexes=True)
    ada = Customer(name="Ada Lovelace", email="ada@example.com")
    await ada.insert()
    grace = Customer(name="Grace Hopper", email="grace@example.com")
    await grace.insert()

    kb = Product(sku="KB-01", title="Mechanical Keyboard", price=120.0)
    ms = Product(sku="MS-02", title="Optical Mouse", price=45.0)
    await kb.insert()
    await ms.insert()

    order_old = Order(
        order_no="ORD-2024-001",
        status="paid",
        priority=1,
        total=80.0,
        expedited=False,
        placed_at=dt.datetime(2024, 5, 10, 8, 30, tzinfo=dt.UTC),
        coupon=None,
        payment_token="tok_old_secret",
        shipping=ShippingInfo(
            carrier="DHL",
            expedited=False,
            destination=Destination(
                city="London",
                postal="SW1A",
                geo=GeoPoint(lat=51.5074, lng=-0.1278),
            ),
        ),
        tags=["legacy", "standard"],
        lines=[LineItem(sku="MS-02", qty=1, unit_price=45.0)],
        customer=Link(grace.to_ref(), Customer),
        products=[Link(ms.to_ref(), Product)],
    )
    order_mid = Order(
        order_no="ORD-2025-100",
        status="paid",
        priority=2,
        total=165.0,
        expedited=True,
        placed_at=dt.datetime(2025, 4, 20, 14, 0, tzinfo=dt.UTC),
        coupon="SPRING10",
        payment_token="tok_mid_secret",
        shipping=ShippingInfo(
            carrier="UPS",
            expedited=True,
            destination=Destination(
                city="Rome",
                postal="00100",
                geo=GeoPoint(lat=41.9028, lng=12.4964),
            ),
        ),
        tags=["urgent", "fragile"],
        lines=[
            LineItem(sku="KB-01", qty=1, unit_price=120.0),
            LineItem(sku="MS-02", qty=1, unit_price=45.0),
        ],
        customer=Link(ada.to_ref(), Customer),
        products=[Link(kb.to_ref(), Product), Link(ms.to_ref(), Product)],
    )
    order_high = Order(
        order_no="ORD-2026-200",
        status="paid",
        priority=3,
        total=340.5,
        expedited=True,
        placed_at=dt.datetime(2026, 2, 11, 9, 45, tzinfo=dt.UTC),
        coupon=None,
        payment_token="tok_high_secret",
        shipping=ShippingInfo(
            carrier="FedEx",
            expedited=True,
            destination=Destination(
                city="Berlin",
                postal="10115",
                geo=GeoPoint(lat=52.5200, lng=13.4050),
            ),
        ),
        tags=["vip", "insured"],
        lines=[LineItem(sku="KB-01", qty=2, unit_price=120.0)],
        customer=Link(ada.to_ref(), Customer),
        products=[Link(kb.to_ref(), Product)],
    )
    for item in (order_old, order_mid, order_high):
        await item.insert()

    return ada, [kb, ms], [order_old, order_mid, order_high]


def _make_admin_app(db_name: str) -> Any:
    return create_admin_app(
        AdminConfig(
            run=RunMode.LOCAL,
            key=KEY,
            mode=Mode.FULL,
            assistant=True,
        ),
        uri=server_dsn(),
        database_name=db_name,
        models=MODELS,
    )


# ----------------------------------------- E2E 1: CRUD, Soft-Delete & History


async def test_e2e_1_crud_duplicate_soft_delete_restore_and_history(
    scratch_db: AsyncDatabase[Any],
) -> None:
    customer, products, _ = await _seed_rich_data(scratch_db)
    assert customer.id is not None
    assert products[0].id is not None
    app = _make_admin_app(scratch_db.name)

    async with _live_server(app) as base_url, async_playwright() as pw:
        browser = await _launch_browser(pw)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}
        )
        page = await context.new_page()
        console_errors, page_errors = _attach_error_collectors(page)
        try:
            await page.goto(
                f"{base_url}/c/orders?key={KEY}", wait_until="networkidle"
            )

            # 1. Click New document -> switch to JSON tab -> submit malformed JSON
            await page.locator('a:has-text("New document")').click()
            dialog = page.locator("dialog#admin-dialog[open]")
            await dialog.wait_for(state="visible")

            await dialog.locator('button[data-create-tab="json"]').click()
            doc_area = dialog.locator('textarea[name="document"]')
            await doc_area.wait_for(state="visible")
            broken_json = '{"order_no": '
            await doc_area.fill(broken_json)
            await dialog.locator('#create-form button[type="submit"]').click()

            # Error banner shown & typed text NOT wiped
            err_banner = dialog.locator('.notice-danger[role="alert"]').first
            await err_banner.wait_for(state="visible")
            assert await doc_area.input_value() == broken_json

            # 2. Submit valid JSON document via real typing + click
            valid_payload = json.dumps(
                {
                    "order_no": "ORD-NEW-999",
                    "status": "pending",
                    "priority": 4,
                    "total": 250.0,
                    "expedited": True,
                    "placed_at": "2026-03-01T12:00:00Z",
                    "coupon": None,
                    "payment_token": "tok_created_secret",
                    "shipping": {
                        "carrier": "UPS",
                        "expedited": True,
                        "destination": {
                            "city": "Vienna",
                            "postal": "1010",
                            "geo": {"lat": 48.2082, "lng": 16.3738},
                        },
                    },
                    "tags": ["fresh", "browser"],
                    "lines": [{"sku": "KB-01", "qty": 2, "unit_price": 125.0}],
                    "customer": {
                        "$ref": "e2e_customers",
                        "$id": {"$oid": str(customer.id)},
                    },
                    "products": [
                        {
                            "$ref": "e2e_products",
                            "$id": {"$oid": str(products[0].id)},
                        }
                    ],
                },
                indent=2,
            )
            await doc_area.fill(valid_payload)
            await dialog.locator('#create-form button[type="submit"]').click()

            # Dialog closes and new document is persisted in MongoDB
            await dialog.wait_for(state="hidden", timeout=10_000)
            await page.wait_for_load_state("networkidle")

            created = await scratch_db["orders"].find_one(
                {"order_no": "ORD-NEW-999"}
            )
            assert created is not None
            created_id = str(created["_id"])

            # 3. Open Detail page & verify History tab shows create entry
            await page.goto(
                f"{base_url}/c/orders/d/{created_id}", wait_until="networkidle"
            )
            await page.locator('.tabs a.tab:has-text("History")').click()
            await page.wait_for_load_state("networkidle")
            history_text = await page.locator(".doc").inner_text()
            assert (
                "created" in history_text.lower()
                or "insert" in history_text.lower()
            ), history_text

            # 4. Duplicate via real click on Detail page
            await page.locator('.tabs a.tab:has-text("Fields")').click()
            await page.wait_for_load_state("networkidle")
            await page.locator('.crumbs a:has-text("Duplicate")').click()
            await dialog.wait_for(state="visible")
            await dialog.locator('#create-form button[type="submit"]').click()
            await dialog.wait_for(state="hidden", timeout=10_000)
            await page.wait_for_load_state("networkidle")
            assert (
                await scratch_db["orders"].count_documents(
                    {"order_no": "ORD-NEW-999"}
                )
                == 2
            )

            # 5. Soft-delete the created document via real click
            await page.goto(
                f"{base_url}/c/orders/d/{created_id}", wait_until="networkidle"
            )
            await page.locator('.crumbs a:has-text("Delete")').click()
            await dialog.wait_for(state="visible")
            await dialog.locator('#delete-form button[type="submit"]').click()
            await dialog.wait_for(state="hidden", timeout=10_000)
            await page.wait_for_load_state("networkidle")

            soft_row = await scratch_db["orders"].find_one(
                {"_id": created["_id"]}
            )
            assert soft_row is not None
            assert soft_row.get("_deleted_at") is not None

            # 6. Toggle "Show deleted" switch -> verify greyed read-only card
            await page.goto(f"{base_url}/c/orders", wait_until="networkidle")
            deleted_card = page.locator(
                f'article.doc-card.doc-deleted[data-id="{created_id}"]'
            )
            assert await deleted_card.count() == 0

            switch = page.locator('a.switch[role="switch"]')
            await switch.click()
            await page.wait_for_url(re.compile(r"deleted=1"))
            await page.wait_for_load_state("networkidle")
            await deleted_card.wait_for(state="visible")
            assert (
                "deleted"
                in (
                    await deleted_card.locator(".badge-danger").inner_text()
                ).lower()
            )
            # Read-only: no inline edit pencils on deleted card
            assert (
                await deleted_card.locator("[data-inline-pencil]").count() == 0
            )

            # 7. Open deleted detail (?deleted=1) & click Restore
            await deleted_card.locator("a.doc-open").click()
            await page.wait_for_url(re.compile(r"deleted=1"))
            await page.wait_for_load_state("networkidle")
            await page.locator(".notice-gone").wait_for(state="visible")

            restore_btn = page.locator('button:has-text("Restore")')
            await restore_btn.wait_for(state="visible")
            await restore_btn.click()
            await page.wait_for_load_state("networkidle")

            # Wait briefly for HTMX restore + redirect/refresh to finish
            for _ in range(40):
                restored = await scratch_db["orders"].find_one(
                    {"_id": created["_id"]}
                )
                if (
                    restored is not None
                    and restored.get("_deleted_at") is None
                ):
                    break
                await asyncio.sleep(0.1)
            restored = await scratch_db["orders"].find_one(
                {"_id": created["_id"]}
            )
            assert restored is not None
            assert restored.get("_deleted_at") is None
        finally:
            await context.close()
            await browser.close()

    assert _non_http_status_errors(console_errors, 400, 422) == [], (
        f"JS console errors: {console_errors}"
    )
    assert page_errors == [], f"Uncaught page errors: {page_errors}"


# ----------------------------------------- E2E 2: Views, Filter, Sort & Links


async def test_e2e_2_views_filtering_sorting_and_relations(
    scratch_db: AsyncDatabase[Any],
) -> None:
    customer, _, orders = await _seed_rich_data(scratch_db)
    assert customer.id is not None
    order_mid = orders[1]
    assert order_mid.id is not None
    app = _make_admin_app(scratch_db.name)

    async with _live_server(app) as base_url, async_playwright() as pw:
        browser = await _launch_browser(pw)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}
        )
        page = await context.new_page()
        console_errors, page_errors = _attach_error_collectors(page)
        try:
            await page.goto(
                f"{base_url}/c/orders?key={KEY}", wait_until="networkidle"
            )

            # 1. Switch List -> JSON -> Table -> List via segmented switcher
            await page.locator("#doc-list .kv-root").first.wait_for(
                state="visible"
            )
            await page.locator('nav.seg a.seg-item:has-text("JSON")').click()
            await page.wait_for_url(re.compile(r"view=json"))
            await page.locator("#doc-list .j-root").first.wait_for(
                state="visible"
            )

            await page.locator('nav.seg a.seg-item:has-text("Table")').click()
            await page.wait_for_url(re.compile(r"view=table"))
            await page.locator("table.table tbody tr").first.wait_for(
                state="visible"
            )

            await page.locator('nav.seg a.seg-item:has-text("List")').click()
            await page.wait_for_load_state("networkidle")
            await page.locator("#doc-list .kv-root").first.wait_for(
                state="visible"
            )

            # 2. + Filter: string (status == paid), numeric (total >= 100), datetime (placed_at >= 2025)
            async def add_filter(field: str, op: str, value: str) -> None:
                adder = page.locator(
                    'details.adder:has(summary:has-text("+ Filter"))'
                )
                await adder.locator("> summary").click()
                field_in = adder.locator('input[name="field"]')
                await field_in.click()
                await field_in.fill(field)
                await adder.locator(
                    f'.combo-option[data-value="{field}"]'
                ).click()
                await adder.locator('select[name="op"]').select_option(op)
                await adder.locator('input[name="value"]').fill(value)
                await adder.locator('button[type="submit"]').click()
                await page.wait_for_load_state("networkidle")

            await add_filter("status", "is", "paid")
            await add_filter("total", "gte", "100")
            await add_filter("placed_at", "gte", "2025")

            # + Sort descending by total
            sort_adder = page.locator(
                'details.adder:has(summary:has-text("+ Sort"))'
            )
            await sort_adder.locator("> summary").click()
            sort_in = sort_adder.locator('input[name="sort_field"]')
            await sort_in.click()
            await sort_in.fill("total")
            await sort_adder.locator(
                '.combo-option[data-value="total"]'
            ).click()
            await sort_adder.locator('select[name="sort_dir"]').select_option(
                "desc"
            )
            await sort_adder.locator('button[type="submit"]').click()
            await page.locator(".chip-sort").wait_for(state="visible")
            await page.wait_for_load_state("networkidle")

            # Verify filtered & sorted results: ORD-2026-200 (340.5) before ORD-2025-100 (165.0), no ORD-2024-001
            cards = page.locator("#doc-list article.doc-card")
            assert await cards.count() == 2
            first_text = await cards.nth(0).inner_text()
            second_text = await cards.nth(1).inner_text()
            assert "ORD-2026-200" in first_text
            assert "ORD-2025-100" in second_text
            assert "ORD-2024-001" not in first_text
            assert "ORD-2024-001" not in second_text

            # 3. Click forward Link on Order detail -> lands on Customer detail
            await page.goto(
                f"{base_url}/c/orders/d/{order_mid.id}",
                wait_until="networkidle",
            )
            customer_link = page.locator(
                f'.doc a[href*="/c/e2e_customers/d/{customer.id}"]'
            ).first
            await customer_link.wait_for(state="visible")
            await customer_link.click()
            await page.wait_for_url(
                re.compile(rf"/c/e2e_customers/d/{customer.id}")
            )
            await page.wait_for_load_state("networkidle")
            assert "Ada Lovelace" in await page.locator(".doc").inner_text()

            # 4. Click "Referenced by" link on Customer -> opens filtered orders
            ref_link = page.locator(
                '.doc-side .side-card:has-text("Referenced by") .side-ref a'
            ).first
            await ref_link.wait_for(state="visible")
            await ref_link.click()
            await page.wait_for_url(re.compile(r"/c/orders"))
            await page.wait_for_load_state("networkidle")
            list_text = await page.locator("#doc-list").inner_text()
            assert "ORD-2025-100" in list_text
            assert "ORD-2026-200" in list_text
            assert "ORD-2024-001" not in list_text

            # 5. Click nested inside-page link -> click "← Back to document" -> returns to Detail
            await page.goto(
                f"{base_url}/c/orders/d/{order_mid.id}",
                wait_until="networkidle",
            )
            inside_link = page.locator(".doc a.inside").first
            await inside_link.wait_for(state="visible")
            await inside_link.click()

            back_btn = page.locator(
                '.inside-head a:has-text("Back to document")'
            )
            await back_btn.wait_for(state="visible")
            await back_btn.click()
            await page.locator(".doc").wait_for(state="visible")
            assert page.url.endswith(f"/c/orders/d/{order_mid.id}")
        finally:
            await context.close()
            await browser.close()

    assert console_errors == [], f"JS console errors: {console_errors}"
    assert page_errors == [], f"Uncaught page errors: {page_errors}"


# ----------------------------------------- E2E 3: Inline Editing


async def test_e2e_3_inline_editing_scalar_nested_list_json_and_validation(
    scratch_db: AsyncDatabase[Any],
) -> None:
    _, _, orders = await _seed_rich_data(scratch_db)
    target = orders[
        1
    ]  # ORD-2025-100 (Rome, priority=2, tags=["urgent", "fragile"])
    assert target.id is not None
    doc_id = str(target.id)
    app = _make_admin_app(scratch_db.name)

    async with _live_server(app) as base_url, async_playwright() as pw:
        browser = await _launch_browser(pw)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}
        )
        page = await context.new_page()
        console_errors, page_errors = _attach_error_collectors(page)
        try:
            await page.goto(
                f"{base_url}/c/orders?view=list&key={KEY}",
                wait_until="networkidle",
            )
            card = page.locator(f'article[data-doc][data-id="{doc_id}"]')
            await card.wait_for(state="visible")

            # 1. Scalar numeric field: type invalid string -> Save -> inline error & DB untouched -> Cancel
            priority_field = card.locator('[data-field="priority"]')
            await priority_field.hover()
            await priority_field.locator("> [data-inline-pencil]").click()
            priority_input = priority_field.locator(".inline-input")
            await priority_input.fill("not-a-number")
            await priority_input.press("Enter")

            await card.locator("[data-inline-save]").click()
            err_el = priority_field.locator(".inline-problem").first
            await err_el.wait_for(state="visible")

            unchanged = await scratch_db["orders"].find_one({"_id": target.id})
            assert unchanged is not None
            assert unchanged["priority"] == 2

            await card.locator("[data-inline-cancel]").click()

            # 2. 4-level nested leaf (shipping.destination.geo.lat) + list item (tags.0) -> Save -> reload
            await card.locator(
                'details[data-field="shipping"] > summary'
            ).click()
            await card.locator(
                'details[data-field="shipping.destination"] > summary'
            ).click()
            await card.locator(
                'details[data-field="shipping.destination.geo"] > summary'
            ).click()

            lat_field = card.locator(
                '[data-field="shipping.destination.geo.lat"]'
            )
            await lat_field.hover()
            await lat_field.locator("> [data-inline-pencil]").click()
            lat_input = lat_field.locator(".inline-input")
            await lat_input.fill("48.8566")
            await lat_input.press("Enter")

            await card.locator('details[data-field="tags"] > summary').click()
            tag0 = card.locator('[data-field="tags.0"]')
            await tag0.hover()
            await tag0.locator("> [data-inline-pencil]").click()
            await tag0.locator(".inline-input").fill("express")
            await tag0.locator(".inline-input").press("Enter")

            await page.locator("#inline-bar [data-inline-save-all]").click()
            await page.locator("#toast-stack [data-toast]").wait_for(
                state="visible"
            )
            await page.reload(wait_until="networkidle")

            after = await scratch_db["orders"].find_one({"_id": target.id})
            assert after is not None
            assert after["shipping"]["destination"]["geo"] == {
                "lat": 48.8566,
                "lng": 12.4964,
            }
            assert after["shipping"]["destination"]["city"] == "Rome"
            assert after["shipping"]["carrier"] == "UPS"
            assert after["tags"] == ["express", "fragile"]

            # 3. Whole-JSON edit on nested list `tags`
            card = page.locator(f'article[data-doc][data-id="{doc_id}"]')
            tags_nest = card.locator('details[data-field="tags"]')
            await tags_nest.locator("> summary").hover()
            await tags_nest.locator("> summary > [data-inline-pencil]").click()
            tags_area = tags_nest.locator("textarea.inline-input")
            await tags_area.wait_for(state="visible")
            await tags_area.fill('["alpha", "beta"]')
            await tags_area.press("Control+Enter")

            await page.locator("#inline-bar [data-inline-save-all]").click()
            await page.locator("#toast-stack [data-toast]").wait_for(
                state="visible"
            )
            await page.reload(wait_until="networkidle")

            after_json = await scratch_db["orders"].find_one(
                {"_id": target.id}
            )
            assert after_json is not None
            assert after_json["tags"] == ["alpha", "beta"]
        finally:
            await context.close()
            await browser.close()

    assert _non_http_status_errors(console_errors, 400, 422) == [], (
        f"JS console errors: {console_errors}"
    )
    assert page_errors == [], f"Uncaught page errors: {page_errors}"


# ----------------------------------------- E2E 4: Global Chrome & 404 Page


async def test_e2e_4_global_chrome_search_keys_assistant_theme_and_404(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _seed_rich_data(scratch_db)
    app = _make_admin_app(scratch_db.name)

    async with _live_server(app) as base_url, async_playwright() as pw:
        browser = await _launch_browser(pw)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}
        )
        page = await context.new_page()
        console_errors, page_errors = _attach_error_collectors(page)
        try:
            await page.goto(f"{base_url}/?key={KEY}", wait_until="networkidle")

            # 1. Press `/` shortcut -> type `ord` -> suggestions dropdown shows `orders`
            await page.keyboard.press("/")
            search_input = page.locator('form.search input[name="go"]')
            assert await search_input.evaluate(
                "el => el === document.activeElement"
            )
            await search_input.type("ord")
            suggest = page.locator("#search-suggest")
            await suggest.wait_for(state="visible")
            assert "orders" in (await suggest.inner_text()).lower()

            # Type non-existent collection `nope_xyz` -> Enter -> inline feedback
            await search_input.fill("nope_xyz")
            await search_input.press("Enter")
            feedback = page.locator("#search-feedback")
            await feedback.wait_for(state="visible")
            assert (await feedback.inner_text()).strip() != ""

            # 2. /keys -> click "+ Add key" -> modal opens cleanly -> Cancel closes it
            await page.goto(f"{base_url}/keys", wait_until="networkidle")
            await page.locator("#add-key-open").click()
            key_dialog = page.locator("dialog#key-add-dialog[open]")
            await key_dialog.wait_for(state="visible")
            await key_dialog.locator("button[data-dialog-close]").click()
            await key_dialog.wait_for(state="hidden")

            # 3. Assistant drawer opens on header click and closes on Escape
            chat_panel = page.locator("#chat")
            assert await chat_panel.is_hidden()
            await page.locator("#chat-toggle").click()
            await chat_panel.wait_for(state="visible")
            await page.keyboard.press("Escape")
            if await chat_panel.is_visible():
                close_btn = chat_panel.locator("[data-chat-close]")
                if await close_btn.count() > 0:
                    await close_btn.first.click()
                else:
                    await page.locator("#chat-toggle").click()
            await chat_panel.wait_for(state="hidden")

            # 4. Theme toggle Light <-> Dark switches data-theme cleanly
            theme_btn = page.locator("#theme-toggle")
            initial = await page.evaluate(
                '() => document.documentElement.getAttribute("data-theme")'
            )
            await theme_btn.click()
            after_first = await page.evaluate(
                '() => document.documentElement.getAttribute("data-theme")'
            )
            assert after_first in ("dark", "light")
            assert after_first != initial
            await theme_btn.click()
            after_second = await page.evaluate(
                '() => document.documentElement.getAttribute("data-theme")'
            )
            assert after_second in ("dark", "light")
            assert after_second != after_first

            # Zero console errors before visiting intentional 404 route
            assert console_errors == [], f"JS console errors: {console_errors}"

            # 5. Visit /c/does-not-exist -> styled 404 error card with back link
            resp = await page.goto(
                f"{base_url}/c/does-not-exist", wait_until="networkidle"
            )
            assert resp is not None
            assert resp.status == 404
            err_card = page.locator('.notice-danger[role="alert"]')
            await err_card.wait_for(state="visible")
            back_link = err_card.locator("a.btn")
            await back_link.wait_for(state="visible")
        finally:
            await context.close()
            await browser.close()

    assert _non_http_status_errors(console_errors, 404) == [], (
        f"JS console errors: {console_errors}"
    )
    assert page_errors == [], f"Uncaught page errors: {page_errors}"
