"""TDD tests for the 5 visual and UX bugs found in the Shape 1 browser audit."""

from __future__ import annotations

import datetime as dt
import os
import socket
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn
from asgi_lifespan import LifespanManager
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import Link
from beanie.platform.admin import AdminConfig, create_admin_app
from tests.support.database import init_on, server_dsn
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

_REAL_PLAYWRIGHT_CACHE = os.environ.get(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path.home() / ".cache" / "ms-playwright"),
)
_KEY = "shape1-visual-fixes-test-key"


class Shape1Customer(Document):
    full_name: str
    email: str

    class Settings:
        name = "customers"


class Shape1Product(Document):
    sku: str
    name: str
    category: str
    brand: str
    price: Decimal
    cost: Decimal
    stock: int
    weight_grams: int
    warehouse: str
    supplier: str
    notes: str = ""
    active: bool = True

    class Settings:
        name = "products"


class Shape1Order(Document):
    order_no: str
    status: str
    total: Decimal
    customer: Link[Shape1Customer]
    placed_at: dt.datetime

    class Settings:
        name = "orders"
        use_soft_delete = True


MODELS: tuple[type[Document], ...] = (
    Shape1Customer,
    Shape1Product,
    Shape1Order,
)


@pytest.fixture
async def seeded_shop(
    scratch_db: AsyncDatabase[Any],
) -> dict[str, Any]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    alice = await Shape1Customer(
        full_name="Alice Mercer", email="alice@example.test"
    ).insert()
    await Shape1Product(
        sku="SKU-001",
        name="Espresso Grinder",
        category="coffee",
        brand="Baratza",
        price=Decimal("249.00"),
        cost=Decimal("140.00"),
        stock=18,
        weight_grams=3200,
        warehouse="eu-west",
        supplier="RoastCo",
    ).insert()
    await Shape1Product(
        sku="SKU-002",
        name="Gooseneck Kettle",
        category="coffee",
        brand="Fellow",
        price=Decimal("165.00"),
        cost=Decimal("92.00"),
        stock=42,
        weight_grams=1150,
        warehouse="us-east",
        supplier="BrewSupply",
    ).insert()
    active_order = await Shape1Order(
        order_no="ORD-201",
        status="paid",
        total=Decimal("249.00"),
        customer=alice,
        placed_at=dt.datetime(2026, 5, 1, 9, 0, tzinfo=dt.UTC),
    ).insert()
    deleted_order = await Shape1Order(
        order_no="ORD-202",
        status="cancelled",
        total=Decimal("165.00"),
        customer=alice,
        placed_at=dt.datetime(2026, 5, 2, 11, 30, tzinfo=dt.UTC),
    ).insert()
    await deleted_order.delete()
    return {
        "active_order_id": str(active_order.id),
        "deleted_order_id": str(deleted_order.id),
    }


@asynccontextmanager
async def _http_client(
    scratch_db: AsyncDatabase[Any],
) -> AsyncIterator[httpx2.AsyncClient]:
    app = create_admin_app(
        AdminConfig(key=_KEY),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=list(MODELS),
    )
    transport = httpx2.ASGITransport(app=app)
    async with (
        LifespanManager(app),
        httpx2.AsyncClient(
            transport=transport, base_url=f"http://{LOCALHOST}"
        ) as client,
    ):
        await client.get(f"/?key={_KEY}")
        yield client


# ------------------------------------------------ HTTP / HTML tests


async def test_sidebar_nav_counts_expose_stable_ids(
    scratch_db: AsyncDatabase[Any],
    seeded_shop: dict[str, Any],
) -> None:
    async with _http_client(scratch_db) as client:
        resp = await client.get("/c/products")
    assert resp.status_code == 200
    assert 'id="nav-count-products"' in resp.text
    assert 'id="nav-count-orders"' in resp.text
    assert 'id="nav-count-customers"' in resp.text


async def test_document_flash_renders_toast_only_without_duplicate_inline_notice(
    scratch_db: AsyncDatabase[Any],
    seeded_shop: dict[str, Any],
) -> None:
    order_id = seeded_shop["active_order_id"]
    async with _http_client(scratch_db) as client:
        resp = await client.get(f"/c/orders/d/{order_id}?flash=added_object")
    assert resp.status_code == 200
    assert "data-toast-message=" in resp.text
    assert "Added by object" in resp.text
    assert 'class="notice notice-ok"' not in resp.text


# ------------------------------------------------ Playwright Chromium E2E tests


async def test_shape1_visual_fixes_in_chromium(
    scratch_db: AsyncDatabase[Any],
    seeded_shop: dict[str, Any],
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _REAL_PLAYWRIGHT_CACHE)

    sock = socket.socket()
    sock.bind((LOCALHOST, 0))
    port = sock.getsockname()[1]
    sock.close()

    base_url = f"http://{LOCALHOST}:{port}"
    app = create_admin_app(
        AdminConfig(key=_KEY),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=list(MODELS),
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
            context = await browser.new_context(
                viewport={"width": 1280, "height": 800}
            )
            page = await context.new_page()
            page.on(
                "console",
                lambda msg: (
                    console_errors.append(msg.text)
                    if msg.type == "error"
                    else None
                ),
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # Authenticate session at 1280x800
            await page.goto(
                f"{base_url}/c/products/query?key={_KEY}&profile=price"
            )
            await page.wait_for_load_state("networkidle")

            # --- Bug 1: Query Run Ctrl+Enter button must NOT overlap .query-side at 1280x800
            run_btn = page.locator('button[name="mode"][value="run"]')
            query_side = page.locator(".query-side")
            query_card = page.locator(".query-card").first
            await run_btn.wait_for(state="visible")
            await query_side.wait_for(state="visible")
            run_box = await run_btn.bounding_box()
            side_box = await query_side.bounding_box()
            card_box = await query_card.bounding_box()
            assert run_box is not None
            assert side_box is not None
            assert card_box is not None
            run_clears_side = (
                run_box["x"] + run_box["width"] <= side_box["x"] + 1
                or side_box["y"] >= run_box["y"] + run_box["height"] - 1
            )
            assert run_clears_side, (
                f"Run button {run_box} overlaps .query-side {side_box} at 1280x800"
            )
            card_clears_side = (
                card_box["x"] + card_box["width"] <= side_box["x"] + 1
                or side_box["y"] >= card_box["y"] + card_box["height"] - 1
            )
            assert card_clears_side, (
                f"Query filter card {card_box} overlaps .query-side {side_box} at 1280x800"
            )

            # --- Bug 2: Schema tab NOTES column must not clip .tag-link & #model-code fits .model-card
            await page.goto(f"{base_url}/c/orders/schema")
            await page.wait_for_load_state("networkidle")
            schema_card = page.locator(".schema-card").first
            link_tag = page.locator(".schema-card .tag-link").first
            model_card = page.locator(".model-card").first
            model_code = page.locator("#model-code")
            await link_tag.wait_for(state="visible")
            await model_code.wait_for(state="visible")
            sc_box = await schema_card.bounding_box()
            tag_box = await link_tag.bounding_box()
            mc_box = await model_card.bounding_box()
            code_box = await model_code.bounding_box()
            assert sc_box is not None
            assert tag_box is not None
            assert mc_box is not None
            assert code_box is not None
            assert (
                tag_box["x"] + tag_box["width"]
                <= sc_box["x"] + sc_box["width"] + 1
            ), (
                f".tag-link {tag_box} is clipped by .schema-card {sc_box} at 1280x800"
            )
            assert (
                code_box["x"] + code_box["width"]
                <= mc_box["x"] + mc_box["width"] + 1
            ), (
                f"#model-code {code_box} overflows .model-card {mc_box} at 1280x800"
            )

            # --- Bug 4a: Soft-deleted detail Delete link has no underline
            deleted_id = seeded_shop["deleted_order_id"]
            await page.goto(f"{base_url}/c/orders/d/{deleted_id}?deleted=1")
            await page.wait_for_load_state("networkidle")
            delete_btn = page.locator(".crumbs a.btn.btn-danger")
            await delete_btn.wait_for(state="visible")
            text_deco = await delete_btn.evaluate(
                "el => getComputedStyle(el).textDecorationLine"
            )
            assert text_deco == "none", (
                f"Expected Delete link textDecorationLine='none', got {text_deco!r}"
            )

            # --- Bug 4b: Flash query param renders toast ONLY, no duplicate inline .notice-ok
            active_id = seeded_shop["active_order_id"]
            await page.goto(
                f"{base_url}/c/orders/d/{active_id}?flash=added_object"
            )
            await page.wait_for_load_state("networkidle")
            toast_ok = page.locator("#toast-stack .toast.toast-ok").first
            await toast_ok.wait_for(state="visible")
            assert await page.locator(".notice.notice-ok").count() == 0, (
                "Duplicate inline .notice-ok must not appear alongside #toast-stack toast"
            )

            # --- Bug 3 & Bug 5: New document drawer single scrollbar + visible sticky footer
            #     + immediate sidebar count update on HTMX create and delete
            await page.goto(f"{base_url}/c/products")
            await page.wait_for_load_state("networkidle")
            nav_count = page.locator("#nav-count-products")
            await nav_count.wait_for(state="visible")
            assert (await nav_count.inner_text()).strip() == "2"

            await page.locator('a.btn-primary[href$="/new"]').click()
            dialog = page.locator("#admin-dialog[open]")
            await dialog.wait_for(state="visible")

            # Bug 3: Only inner drawer body scrolls (no double scrollbar), and Create/Cancel stay in view
            dialog_overflow_y = await dialog.evaluate(
                "el => getComputedStyle(el).overflowY"
            )
            assert dialog_overflow_y == "hidden", (
                f"Expected drawer dialog overflowY='hidden' to avoid double scrollbar, got {dialog_overflow_y!r}"
            )
            drawer_body = dialog.locator(".create-drawer-body")
            await drawer_body.wait_for(state="visible")
            body_overflow_y = await drawer_body.evaluate(
                "el => getComputedStyle(el).overflowY"
            )
            assert body_overflow_y in ("auto", "scroll"), (
                f"Expected .create-drawer-body to scroll, got overflowY={body_overflow_y!r}"
            )
            dialog_box = await dialog.bounding_box()
            create_btn = dialog.locator('#create-form button[type="submit"]')
            cancel_btn = dialog.locator("#create-form [data-dialog-close]")
            create_box = await create_btn.bounding_box()
            cancel_box = await cancel_btn.bounding_box()
            assert dialog_box is not None
            assert create_box is not None
            assert cancel_box is not None
            assert (
                create_box["y"] + create_box["height"]
                <= dialog_box["y"] + dialog_box["height"] + 1
            ), (
                f"Create button {create_box} is clipped outside drawer {dialog_box}"
            )
            assert (
                cancel_box["y"] + cancel_box["height"]
                <= dialog_box["y"] + dialog_box["height"] + 1
            ), (
                f"Cancel button {cancel_box} is clipped outside drawer {dialog_box}"
            )

            # Fill the Create form and submit via HTMX
            await dialog.locator('input[name="f_sku"]').fill("SKU-003")
            await dialog.locator('input[name="f_name"]').fill(
                "Precision Scale"
            )
            await dialog.locator('input[name="f_category"]').fill("coffee")
            await dialog.locator('input[name="f_brand"]').fill("Acaia")
            await dialog.locator('input[name="f_price"]').fill("199.00")
            await dialog.locator('input[name="f_cost"]').fill("110.00")
            await dialog.locator('input[name="f_stock"]').fill("15")
            await dialog.locator('input[name="f_weight_grams"]').fill("450")
            await dialog.locator('input[name="f_warehouse"]').fill("eu-west")
            await dialog.locator('input[name="f_supplier"]').fill("BrewSupply")
            await create_btn.click()

            # Wait for toast + dialog close + sidebar count increment (no full reload)
            await page.locator(
                "#toast-stack .toast.toast-ok", has_text="Document created"
            ).wait_for(state="visible")
            assert await page.locator(".notice.notice-ok").count() == 0
            await page.wait_for_function(
                "() => { const el = document.getElementById('nav-count-products'); return el && el.textContent.trim() === '3'; }",
                timeout=5000,
            )

            # Navigate back to /c/products via sidebar link and delete one document via HTMX
            await page.locator('a.nav-link[href$="/c/products"]').click()
            await page.locator("#doc-list article.doc-card").first.wait_for(
                state="visible"
            )
            assert (await nav_count.inner_text()).strip() == "3"

            first_delete = page.locator(
                "#doc-list article.doc-card a.btn-danger-text"
            ).first
            await first_delete.click()
            await dialog.wait_for(state="visible")
            await dialog.locator('#delete-form button[type="submit"]').click()
            await page.locator(
                "#toast-stack .toast.toast-ok", has_text="deleted"
            ).wait_for(state="visible")
            await page.wait_for_function(
                "() => { const el = document.getElementById('nav-count-products'); return el && el.textContent.trim() === '2'; }",
                timeout=5000,
            )

            await browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=3)

    assert console_errors == []
    assert page_errors == []
