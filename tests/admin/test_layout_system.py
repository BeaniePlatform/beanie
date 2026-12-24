"""Feature and real Chromium Playwright E2E tests for #1391 (Layout & Component System)
and #1392 A (Zero second-left-sidebar jump on Analysis & Notebook).
"""

from __future__ import annotations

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
from beanie.platform.admin import AdminConfig, create_admin_app
from tests.support.admin import KEY, open_admin_client
from tests.support.database import init_on, server_dsn
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

_REAL_PLAYWRIGHT_CACHE = os.environ.get(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path.home() / ".cache" / "ms-playwright"),
)


class LayoutAddress(BaseModel):
    warehouse: str
    city: str
    country: str


class LayoutLineItem(BaseModel):
    sku: str
    qty: int
    price: Decimal


class LayoutCustomer(Document):
    name: str
    email: str

    class Settings:
        name = "customers"


class LayoutOrder(Document):
    order_no: str
    status: str
    total: Decimal
    currency: str
    channel: str
    region: str
    priority: int
    coupon: str | None = None
    notes: str | None = None
    carrier: str = "UPS"
    tracking: str = "TRK-0001"
    shipping: LayoutAddress
    items: list[LayoutLineItem]

    class Settings:
        name = "orders"
        use_soft_delete = True


MODELS: tuple[type[Document], ...] = (LayoutCustomer, LayoutOrder)


@pytest.fixture
async def layout_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


async def _seed_layout_data() -> list[LayoutOrder]:
    await LayoutCustomer(name="Ada Lovelace", email="ada@example.com").insert()
    orders: list[LayoutOrder] = []
    for idx in range(3):
        order = LayoutOrder(
            order_no=f"ORD-1391-{idx:04d}",
            status="paid" if idx % 2 == 0 else "pending",
            total=Decimal("120.50") + Decimal(idx * 15),
            currency="EUR",
            channel="web",
            region="EU-CENTRAL",
            priority=idx + 1,
            coupon="SAVE10" if idx == 0 else None,
            notes=f"Delivery instruction {idx} with extra length for layout verification",
            carrier="DHL",
            tracking=f"TRK-139100{idx}",
            shipping=LayoutAddress(
                warehouse=f"WH-{idx}",
                city="Berlin",
                country="DE",
            ),
            items=[
                LayoutLineItem(sku="ITEM-1", qty=1, price=Decimal("90.50")),
                LayoutLineItem(sku="ITEM-2", qty=2, price=Decimal("15.00")),
            ],
        )
        await order.insert()
        orders.append(order)
    return orders


# ----------------------------------------------------- HTTP / HTML assertions


async def test_no_second_sidebar_and_collapsible_drawers_html(
    scratch_db: AsyncDatabase[Any],
    layout_models: tuple[type[Document], ...],
    tmp_path: Path,
) -> None:
    await _seed_layout_data()
    config = AdminConfig(
        run=RunMode.LOCAL,
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path),
    )
    async with open_admin_client(
        scratch_db, config, models=layout_models
    ) as client:
        an_html = (await client.get("/c/orders/analysis")).text
        assert 'id="side2"' not in an_html
        assert 'class="sidebar2"' not in an_html
        assert re.search(
            r'<details\b[^>]*class="[^"]*\bref-drawer\b[^"]*"(?![^>]*\bopen\b)',
            an_html,
        ), "Analysis must have a closed-by-default .ref-drawer for Fields"
        assert "Fields of LayoutOrder" in an_html
        assert "style=" not in an_html

        # Decision #1395: collection tab is labeled "Query" (route stays /c/orders/query)
        # and redundant "Database query" is removed from the left sidebar.
        tabs_html = an_html.split('<nav class="tabs"')[1].split("</nav>")[0]
        assert ">Query<" in tabs_html
        assert "/c/orders/query" in tabs_html
        assert ">Aggregation<" not in tabs_html
        sidebar_html = an_html.split('class="sidebar"')[1].split("</nav>")[0]
        assert ">Database query<" not in sidebar_html

        opened = await client.get("/notebook")
        assert opened.status_code == 303
        nb_html = (await client.get(opened.headers["location"])).text
        assert 'id="side2"' not in nb_html
        assert 'class="sidebar2"' not in nb_html
        assert re.search(
            r'<details\b[^>]*class="[^"]*\bref-drawer\b[^"]*"(?![^>]*\bopen\b)',
            nb_html,
        ), (
            "Notebook must have a closed-by-default .ref-drawer for Ready in every cell"
        )
        assert "Ready in every cell" in nb_html
        assert "style=" not in nb_html


# ---------------------------------------------- real Chromium Playwright E2E


async def test_layout_system_and_zero_sidebar_jump_in_chromium(
    scratch_db: AsyncDatabase[Any],
    layout_models: tuple[type[Document], ...],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _REAL_PLAYWRIGHT_CACHE)
    await _seed_layout_data()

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
        models=layout_models,
    )
    uv_config = uvicorn.Config(
        app, host=LOCALHOST, port=port, log_level="error"
    )
    server = uvicorn.Server(uv_config)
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
                viewport={"width": 1280, "height": 800},
                permissions=["clipboard-read", "clipboard-write"],
            )
            page = await context.new_page()
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # 1. Exact X-coordinate lock of <h1> and .tabs across all 5 collection tabs
            tab_paths = [
                "/c/orders",
                "/c/orders/schema",
                "/c/orders/indexes",
                "/c/orders/query",
                "/c/orders/analysis",
            ]
            h1_xs: dict[str, float] = {}
            tabs_xs: dict[str, float] = {}
            for path in tab_paths:
                await page.goto(f"{base_url}{path}?key={key}")
                await page.wait_for_load_state("networkidle")
                h1_box = await page.locator(
                    "main h1.page-title"
                ).first.bounding_box()
                tabs_box = await page.locator(
                    "main nav.tabs"
                ).first.bounding_box()
                assert h1_box is not None, f"Missing h1 on {path}"
                assert tabs_box is not None, f"Missing .tabs on {path}"
                h1_xs[path] = h1_box["x"]
                tabs_xs[path] = tabs_box["x"]
                assert await page.locator("#side2").count() == 0, (
                    f"Unexpected #side2 on {path}"
                )

            base_h1_x = h1_xs["/c/orders"]
            base_tabs_x = tabs_xs["/c/orders"]
            for path in tab_paths[1:]:
                assert abs(h1_xs[path] - base_h1_x) < 2.0, (
                    f"h1 jumped on {path}: {h1_xs}"
                )
                assert abs(tabs_xs[path] - base_tabs_x) < 2.0, (
                    f".tabs jumped on {path}: {tabs_xs}"
                )

            # 2. Zero horizontal page overflow at 1280x800 across all major routes
            overflow_paths = [
                "/",
                "/c/orders",
                "/c/orders?view=table",
                "/c/orders/schema",
                "/c/orders/indexes",
                "/c/orders/query",
                "/c/orders/analysis",
                "/notebook",
                "/keys",
            ]
            for path in overflow_paths:
                sep = "&" if "?" in path else "?"
                await page.goto(f"{base_url}{path}{sep}key={key}")
                await page.wait_for_load_state("networkidle")
                dims = await page.evaluate(
                    "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })"
                )
                assert dims["sw"] <= dims["iw"], (
                    f"Horizontal overflow on {path}: scrollWidth={dims['sw']} > innerWidth={dims['iw']}"
                )

            # 3a. Analysis: collapsible Fields drawer (closed by default, opens on click)
            await page.goto(f"{base_url}/c/orders/analysis?key={key}")
            await page.wait_for_load_state("networkidle")
            an_drawer = page.locator("details.ref-drawer").first
            await an_drawer.wait_for(state="visible")
            assert await an_drawer.evaluate("el => el.open") is False
            await an_drawer.locator("summary").click()
            assert await an_drawer.evaluate("el => el.open") is True
            drawer_text = await an_drawer.inner_text()
            assert "order_no" in drawer_text
            assert "total" in drawer_text
            # Still zero horizontal overflow with drawer open
            dims_open = await page.evaluate(
                "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })"
            )
            assert dims_open["sw"] <= dims_open["iw"]

            # 3b. Notebook: no #side2, collapsible Ready in every cell drawer (closed by default, opens on click)
            await page.goto(f"{base_url}/notebook?key={key}")
            await page.wait_for_load_state("networkidle")
            # /notebook redirects on first visit, or lists notebooks on second visit
            if "/notebook/" not in page.url:
                await page.locator(
                    '.panel a[href*="/notebook/"]'
                ).first.click()
                await page.wait_for_load_state("networkidle")
            assert await page.locator("#side2").count() == 0
            nb_drawer = page.locator("details.ref-drawer").first
            await nb_drawer.wait_for(state="visible")
            assert await nb_drawer.evaluate("el => el.open") is False
            await nb_drawer.locator("summary").click()
            assert await nb_drawer.evaluate("el => el.open") is True
            nb_ref_text = await nb_drawer.inner_text()
            assert "chart" in nb_ref_text
            assert "client" in nb_ref_text

            # 4. Tier 1 #toast-stack: Copy button -> .toast-ok in viewport, dismissible; HTMX error -> .toast-err
            await page.goto(f"{base_url}/c/orders/schema?key={key}")
            await page.wait_for_load_state("networkidle")
            scroll_before = await page.evaluate("() => window.scrollY")
            await page.locator('[data-copy="#model-code"]').click()
            ok_toast = page.locator("#toast-stack .toast.toast-ok").first
            await ok_toast.wait_for(state="visible")
            assert "Copied to clipboard" in (await ok_toast.inner_text())
            toast_box = await ok_toast.bounding_box()
            assert toast_box is not None
            assert toast_box["x"] >= 0
            assert toast_box["y"] >= 0
            assert toast_box["x"] + toast_box["width"] <= 1280
            assert toast_box["y"] + toast_box["height"] <= 800
            scroll_after = await page.evaluate("() => window.scrollY")
            assert scroll_after == scroll_before
            await ok_toast.locator(".toast-close").click()
            assert (
                await page.locator("#toast-stack .toast.toast-ok").count() == 0
            )

            # HTMX error -> .toast-err stays until dismissed
            await page.evaluate(
                """() => {
                    document.body.dispatchEvent(
                        new CustomEvent("htmx:sendError", {
                            bubbles: true,
                            detail: { xhr: { status: 0 } }
                        })
                    );
                }"""
            )
            err_toast = page.locator("#toast-stack .toast.toast-err").first
            await err_toast.wait_for(state="visible")
            err_box = await err_toast.bounding_box()
            assert err_box is not None
            assert err_box["y"] + err_box["height"] <= 800
            await err_toast.locator(".toast-close").click()
            assert (
                await page.locator("#toast-stack .toast.toast-err").count()
                == 0
            )

            # window.beanieToast helper is exposed
            has_helper = await page.evaluate(
                "() => typeof window.beanieToast === 'function'"
            )
            assert has_helper is True

            # 5. Standardized .adder dropdown stays within viewport & closes on Escape / outside click
            await page.goto(f"{base_url}/c/orders/query?key={key}")
            await page.wait_for_load_state("networkidle")
            saved_details = page.locator(
                '.query-head details.adder:has(summary:has-text("Saved queries"))'
            )
            saved_summary = saved_details.locator("summary")
            await saved_summary.click()
            saved_drop = saved_details.locator(".drop")
            await saved_drop.wait_for(state="visible")
            drop_box = await saved_drop.bounding_box()
            assert drop_box is not None
            assert drop_box["x"] >= 0
            assert drop_box["y"] >= 0
            assert drop_box["x"] + drop_box["width"] <= 1280
            assert drop_box["y"] + drop_box["height"] <= 800

            # Escape closes it
            await page.keyboard.press("Escape")
            assert await saved_details.evaluate("el => el.open") is False

            # Outside click closes it
            await saved_summary.click()
            assert await saved_details.evaluate("el => el.open") is True
            await page.locator("main h1.page-title").first.click()
            assert await saved_details.evaluate("el => el.open") is False

            # 6. Sidebar (i) icon sits on the COLLECTIONS heading row and opens to the right
            heading_box = await page.locator(
                ".sidebar .nav-title"
            ).first.bounding_box()
            info_btn = page.locator(".sidebar .nav-info-btn").first
            info_btn_box = await info_btn.bounding_box()
            sidebar_box = await page.locator(".sidebar").first.bounding_box()
            assert heading_box is not None
            assert info_btn_box is not None
            assert sidebar_box is not None
            assert abs(info_btn_box["y"] - heading_box["y"]) < 14, (
                f"(i) icon not aligned with COLLECTIONS heading: btn={info_btn_box}, heading={heading_box}"
            )
            await info_btn.click()
            info_pop = page.locator(".sidebar .nav-info-pop").first
            await info_pop.wait_for(state="visible")
            pop_box = await info_pop.bounding_box()
            assert pop_box is not None
            assert (
                pop_box["x"] >= sidebar_box["x"] + sidebar_box["width"] - 20
            ), (
                f"(i) popover should open to the right of sidebar: pop={pop_box}, sidebar={sidebar_box}"
            )
            await info_btn.click()

            await context.close()
            await browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)

    assert console_errors == [], f"Browser console errors: {console_errors}"
    assert page_errors == [], f"Browser page errors: {page_errors}"
