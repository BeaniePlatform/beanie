"""TDD tests for the 8 UX bugs found in the Shape 2 blind browser audit."""

from __future__ import annotations

import datetime as dt
import os
import re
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
from beanie.platform.admin import AdminConfig, create_admin_app
from tests.support.database import init_on, server_dsn
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

_REAL_PLAYWRIGHT_CACHE = os.environ.get(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path.home() / ".cache" / "ms-playwright"),
)
_KEY = "shape2-ux-fixes-test-key"


class Shape2Order(Document):
    order_no: str
    region: str
    status: str
    total: Decimal
    placed_at: dt.datetime

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (Shape2Order,)


@pytest.fixture
async def seeded_orders(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    await Shape2Order(
        order_no="ORD-101",
        region="eu-west",
        status="paid",
        total=Decimal("120.50"),
        placed_at=dt.datetime(2026, 3, 15, 10, 0, tzinfo=dt.UTC),
    ).insert()
    await Shape2Order(
        order_no="ORD-102",
        region="us-east",
        status="pending",
        total=Decimal("85.00"),
        placed_at=dt.datetime(2026, 4, 20, 14, 30, tzinfo=dt.UTC),
    ).insert()
    return MODELS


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


async def test_missing_document_404_links_back_to_parent_collection(
    scratch_db: AsyncDatabase[Any],
    seeded_orders: tuple[type[Document], ...],
) -> None:
    async with _http_client(scratch_db) as client:
        resp = await client.get("/c/orders/d/000000000000000000000000")
    assert resp.status_code == 404
    assert "There is no such document" in resp.text
    assert 'href="/c/orders"' in resp.text
    assert "Back to orders" in resp.text


async def test_analysis_zero_row_filter_still_populates_chart_columns_from_schema(
    scratch_db: AsyncDatabase[Any],
    seeded_orders: tuple[type[Document], ...],
) -> None:
    async with _http_client(scratch_db) as client:
        resp = await client.get(
            "/c/orders/analysis",
            params={"s": "filter|region|is|no-such-region"},
        )
    assert resp.status_code == 200
    assert "0 rows" in resp.text
    match = re.search(
        r'<datalist id="columns">(.*?)</datalist>', resp.text, re.DOTALL
    )
    assert match is not None
    datalist_html = match.group(1)
    assert 'value="region"' in datalist_html
    assert 'value="total"' in datalist_html
    assert 'value="status"' in datalist_html


async def test_browse_filter_exposes_date_fields_and_picker(
    scratch_db: AsyncDatabase[Any],
    seeded_orders: tuple[type[Document], ...],
) -> None:
    async with _http_client(scratch_db) as client:
        resp = await client.get("/c/orders")
    assert resp.status_code == 200
    assert "data-date-fields=" in resp.text
    assert "placed_at" in resp.text
    assert 'class="input date-pick"' in resp.text


async def test_assistant_drawer_hides_api_key_warning_when_ollama_selected(
    scratch_db: AsyncDatabase[Any],
    seeded_orders: tuple[type[Document], ...],
    monkeypatch: Any,
) -> None:
    for env_name in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "MISTRAL_API_KEY",
        "GROQ_API_KEY",
        "COHERE_API_KEY",
        "DEEPSEEK_API_KEY",
        "OPENROUTER_API_KEY",
        "XAI_API_KEY",
    ):
        monkeypatch.delenv(env_name, raising=False)

    async with _http_client(scratch_db) as client:
        resp = await client.get("/assistant/panel")
    assert resp.status_code == 200
    assert "ollama" in resp.text
    assert "Add one on the Keys page" not in resp.text
    assert "The assistant needs a key for an AI provider" not in resp.text


# ------------------------------------------------ Playwright Chromium E2E tests


async def test_shape2_ux_fixes_in_chromium(
    scratch_db: AsyncDatabase[Any],
    seeded_orders: tuple[type[Document], ...],
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _REAL_PLAYWRIGHT_CACHE)
    for env_name in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        monkeypatch.delenv(env_name, raising=False)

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
                viewport={"width": 1280, "height": 860}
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

            # --- Bug 1: Analysis Group by combobox filters on typing `region` and closes on blur
            await page.goto(f"{base_url}/c/orders/analysis?key={_KEY}")
            await page.wait_for_load_state("networkidle")
            await page.locator("details.step-add > summary").click()
            group_details = page.locator(
                "details.step-add details.step-kind", has_text="Group"
            )
            await group_details.locator("summary").click()
            group_input = group_details.locator('input[name="a1"]')
            group_list = group_details.locator(".combo-list")
            await group_input.click()
            await group_list.wait_for(state="visible")
            await group_input.fill("region")
            options = await group_list.locator(
                ".combo-option"
            ).all_inner_texts()
            assert options == ["region"], (
                f"Expected only ['region'] after typing 'region', got {options}"
            )
            # Tab / blur to Results must immediately close the combobox dropdown
            results_input = group_details.locator('input[name="a2"]')
            await results_input.focus()
            assert await group_list.is_hidden(), (
                "Combobox dropdown must close on blur so it never occludes Results or Add"
            )

            # --- Bug 5: Analysis 0-row filter still populates chart X/Y pickers from schema
            await page.goto(
                f"{base_url}/c/orders/analysis?s=filter|region|is|no-such-region"
            )
            await page.wait_for_load_state("networkidle")
            show_card = page.locator(".step-card", has_text="Show as")
            await show_card.locator("summary.step-edit").click()
            await show_card.locator('select[name="show"]').select_option("bar")
            x_input = show_card.locator('input[name="x"]')
            await x_input.click()
            x_list = show_card.locator('[data-show-axis="x"] .combo-list')
            await x_list.wait_for(state="visible")
            x_opts = await x_list.locator(".combo-option").all_inner_texts()
            assert "region" in x_opts, (
                f"Expected 'region' in X picker on 0-row filter, got {x_opts}"
            )
            assert "total" in x_opts, (
                f"Expected 'total' in X picker on 0-row filter, got {x_opts}"
            )

            # --- Bug 2: Escape in + Sort combobox closes ONLY combobox, keeping + Sort open
            await page.goto(f"{base_url}/c/orders")
            await page.wait_for_load_state("networkidle")
            sort_adder = page.locator("details.adder", has_text="+ Sort")
            await sort_adder.locator("summary").click()
            sort_input = sort_adder.locator('input[name="sort_field"]')
            sort_list = sort_adder.locator(".combo-list")
            await sort_input.click()
            await sort_list.wait_for(state="visible")
            await page.keyboard.press("Escape")
            assert await sort_list.is_hidden(), (
                "First Escape must close the combobox list"
            )
            assert await sort_adder.evaluate("el => el.open") is True, (
                "First Escape must keep the + Sort popover open"
            )
            await page.keyboard.press("Escape")
            assert await sort_adder.evaluate("el => el.open") is False, (
                "Second Escape must close the + Sort popover"
            )

            # --- Bug 6: Browse + Filter datetime field shows placeholder + date picker
            filter_adder = page.locator("details.adder", has_text="+ Filter")
            await filter_adder.locator("summary").click()
            await filter_adder.locator('input[name="field"]').fill("placed_at")
            val_input = filter_adder.locator('input[name="value"]')
            assert (
                await val_input.get_attribute("placeholder")
                == "YYYY-MM-DD or 2025"
            )
            assert await filter_adder.locator("input.date-pick").is_visible()
            await page.keyboard.press("Escape")
            await page.keyboard.press("Escape")

            # --- Bug 7: Inline validation error wraps below diff row cleanly
            first_card = page.locator("#doc-list article.doc-card").first
            total_row = first_card.locator('.kv[data-field="total"]')
            await total_row.hover()
            await total_row.locator("[data-inline-pencil]").click()
            await total_row.locator(".inline-input").fill("not-a-number")
            await total_row.locator(".inline-input").press("Enter")
            await first_card.locator("[data-inline-save]").click()
            problem_box = total_row.locator(".inline-problem")
            await problem_box.wait_for(state="visible")
            diff_box = await total_row.locator(
                ".inline-changed"
            ).bounding_box()
            err_box = await problem_box.bounding_box()
            assert diff_box is not None
            assert err_box is not None
            assert err_box["y"] >= diff_box["y"] + diff_box["height"] - 2, (
                f"Expected inline-problem below inline-changed: diff={diff_box}, err={err_box}"
            )
            assert diff_box["height"] <= 40, (
                f"Expected inline-changed not to wrap into 3+ lines: height={diff_box['height']}"
            )

            # --- Bug 3: 404 document page has "Back to orders" linking to /c/orders
            await page.goto(f"{base_url}/c/orders/d/000000000000000000000000")
            await page.wait_for_load_state("networkidle")
            back_link = page.locator(
                'a.btn[href="/c/orders"]', has_text="Back to orders"
            )
            await back_link.wait_for(state="visible")

            # --- Bug 4: Query Find Sort input is single-line matching Limit height
            #     and .ac-menu never covers .editor-issue
            await page.goto(f"{base_url}/c/orders/query?qmode=find")
            await page.wait_for_load_state("networkidle")
            sort_box = await page.locator(
                '.query-find-sort input[name="sort"]'
            ).bounding_box()
            limit_box = await page.locator(
                '.query-find-limit input[name="limit"]'
            ).bounding_box()
            assert sort_box is not None
            assert limit_box is not None
            assert abs(sort_box["height"] - limit_box["height"]) <= 4, (
                f"Sort input height {sort_box['height']} must match Limit height {limit_box['height']}"
            )
            assert sort_box["height"] <= 48, (
                f"Sort input must be single-line, got height {sort_box['height']}"
            )
            # Trigger autocomplete while JSON is incomplete (editor-issue visible)
            q_area = page.locator('.query-editor-wrap textarea[name="q"]')
            await q_area.click()
            await q_area.fill('{"reg')
            q_issue = page.locator(".query-card .editor-issue")
            q_menu = page.locator(".query-editor-wrap .ac-menu")
            await q_issue.wait_for(state="visible")
            await q_menu.wait_for(state="visible")
            issue_box = await q_issue.bounding_box()
            menu_box = await q_menu.bounding_box()
            assert issue_box is not None
            assert menu_box is not None
            overlaps = not (
                menu_box["y"] >= issue_box["y"] + issue_box["height"] - 1
                or menu_box["y"] + menu_box["height"] <= issue_box["y"] + 1
            )
            assert not overlaps, (
                f".ac-menu ({menu_box}) must not overlap .editor-issue ({issue_box})"
            )

            # --- Bug 8: Theme toggle aria-label and title dynamically reflect target mode
            toggle = page.locator("#theme-toggle")
            await page.evaluate(
                "() => { document.documentElement.setAttribute('data-theme', 'light'); }"
            )
            await page.reload()
            await page.wait_for_load_state("networkidle")
            # Ensure localStorage light -> aria-label says Switch to dark mode
            await page.evaluate(
                "() => { localStorage.setItem('beanie-admin-theme', 'light'); }"
            )
            await page.reload()
            await page.wait_for_load_state("networkidle")
            assert (
                await toggle.get_attribute("aria-label")
                == "Switch to dark mode"
            )
            assert await toggle.get_attribute("title") == "Switch to dark mode"
            await toggle.click()
            assert (
                await toggle.get_attribute("aria-label")
                == "Switch to light mode"
            )
            assert (
                await toggle.get_attribute("title") == "Switch to light mode"
            )
            await toggle.click()
            assert (
                await toggle.get_attribute("aria-label")
                == "Switch to dark mode"
            )
            assert await toggle.get_attribute("title") == "Switch to dark mode"

            await browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=3)

    unexpected_console = [
        msg for msg in console_errors if "404 (Not Found)" not in msg
    ]
    assert unexpected_console == []
    assert page_errors == []
