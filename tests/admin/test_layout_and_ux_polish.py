"""Feature and real Chromium Playwright E2E tests for BT-315 UX Fix Batch 1."""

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


class UxAddress(BaseModel):
    warehouse: str
    city: str
    country: str


class UxLineItem(BaseModel):
    sku: str
    qty: int
    price: Decimal


class UxCustomer(Document):
    name: str
    email: str

    class Settings:
        name = "customers"


class UxOrder(Document):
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
    shipping: UxAddress
    items: list[UxLineItem]

    class Settings:
        name = "orders"
        use_soft_delete = True


MODELS: tuple[type[Document], ...] = (UxCustomer, UxOrder)


@pytest.fixture
async def ux_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


async def _seed_data() -> list[UxOrder]:
    await UxCustomer(name="Ada Lovelace", email="ada@example.com").insert()
    orders: list[UxOrder] = []
    for idx in range(4):
        order = UxOrder(
            order_no=f"ORD-2026-{idx:04d}",
            status="paid" if idx % 2 == 0 else "pending",
            total=Decimal("149.95") + Decimal(idx * 10),
            currency="EUR",
            channel="web",
            region="EU-WEST",
            priority=idx + 1,
            coupon="SPRING20" if idx < 3 else None,
            notes=f"Long customer delivery note number {idx} for horizontal scroll test"
            if idx < 3
            else None,
            carrier="DHL",
            tracking=f"TRK-998877{idx}",
            shipping=UxAddress(
                warehouse=f"WH-{idx}",
                city="Berlin",
                country="DE",
            ),
            items=[
                UxLineItem(sku="KB-01", qty=1, price=Decimal("99.95")),
                UxLineItem(sku="MS-02", qty=2, price=Decimal("25.00")),
            ],
        )
        await order.insert()
        orders.append(order)
    return orders


# ----------------------------------------------------- HTTP / HTML assertions


async def test_html_ux_fixes_batch1(
    scratch_db: AsyncDatabase[Any],
    ux_models: tuple[type[Document], ...],
    tmp_path: Path,
) -> None:
    orders = await _seed_data()
    config = AdminConfig(
        run=RunMode.LOCAL,
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path),
    )
    async with open_admin_client(
        scratch_db, config, models=ux_models
    ) as client:
        # 13a. Home Collections table shows doc counts
        home_html = (await client.get("/")).text
        assert "Documents" in home_html
        assert ">4<" in home_html

        # 12a. Query: Profile of a field -> Show is secondary, not primary
        query_html = (await client.get("/c/orders/query")).text
        profile_section = query_html.split("Profile of a field")[1]
        assert "btn-secondary" in profile_section
        assert "btn-primary" not in profile_section

        # 12b. JSON view: no doubled brackets `[ [] 2 items ]` or `{ {} 3 fields }`
        json_html = (await client.get("/c/orders?view=json")).text
        assert "[] 2 items" not in json_html
        assert "{} 3 fields" not in json_html
        assert "2 items" in json_html
        # 5c. No nested <button> inside <summary>
        assert not re.search(
            r"<summary[^>]*>(?:(?!</summary>).)*?<button\b.*?</summary>",
            json_html,
            re.S,
        )

        # 6a. List cards: Delete is rightmost (after Open and Duplicate)
        list_html = (await client.get("/c/orders?view=list")).text
        assert not re.search(
            r"<summary[^>]*>(?:(?!</summary>).)*?<button\b.*?</summary>",
            list_html,
            re.S,
        )
        head_match = re.search(
            r'<header class="doc-card-head">(.*?)</header>', list_html, re.S
        )
        assert head_match is not None
        card_head = head_match.group(1)
        assert card_head.index("Open") < card_head.index("Delete")
        assert card_head.index("Duplicate") < card_head.index("Delete")

        # 6b & 4c. Table view: Delete is rightmost; _id cells are distinguishable
        table_html = (await client.get("/c/orders?view=table")).text
        open_col_match = re.search(
            r'<td class="open-col">(.*?)</td>', table_html, re.S
        )
        assert open_col_match is not None
        open_col = open_col_match.group(1)
        assert open_col.index("Open") < open_col.index("Delete")
        assert open_col.index("Duplicate") < open_col.index("Delete")

        id_texts = re.findall(
            r'<a class="id-link mono"[^>]*>([^<]+)</a>', table_html
        )
        assert len(id_texts) >= 4
        assert len(set(id_texts)) == len(id_texts), (
            f"Table _id short labels collided: {id_texts}"
        )

        # 8c. Inside-page has top Back to document button
        first_id = str(orders[0].id)
        inside_html = (
            await client.get(f"/c/orders/d/{first_id}/in?path=items")
        ).text
        assert "Back to document" in inside_html
        assert inside_html.index("Back to document") < inside_html.index(
            "<table"
        )

        # 6c, 7c, 13c. Notebook list & notebook page controls
        opened = await client.get("/notebook")
        assert opened.status_code == 303
        nb_html = (await client.get(opened.headers["location"])).text
        assert "btn-danger-text" in nb_html
        assert (
            'class="btn btn-secondary" type="submit">Stop the running cell'
            in nb_html
        )
        assert 'class="btn btn-secondary" href="' in nb_html
        assert "Export .ipynb" in nb_html

        notebooks_html = (await client.get("/notebook")).text
        assert "nb-import-form" in notebooks_html
        assert "nb-file-input" in notebooks_html
        assert "btn-danger-text" in notebooks_html

        # 13b. Keys modal: dialog-panel, placeholder default provider (not alibaba)
        keys_html = (await client.get("/keys")).text
        assert "dialog-panel" in keys_html
        select_match = re.search(
            r'<select[^>]*id="key-provider"[^>]*>(.*?)</select>',
            keys_html,
            re.S,
        )
        assert select_match is not None
        first_option = re.search(
            r"<option[^>]*>(.*?)</option>", select_match.group(1)
        )
        assert first_option is not None
        assert "alibaba" not in first_option.group(1).lower()

        # Zero inline styles across all rendered pages
        for page_html in (
            home_html,
            query_html,
            json_html,
            list_html,
            table_html,
            inside_html,
            nb_html,
            keys_html,
        ):
            assert "style=" not in page_html


# ---------------------------------------------- real Chromium Playwright E2E


async def test_ux_fixes_batch1_in_real_chromium(
    scratch_db: AsyncDatabase[Any],
    ux_models: tuple[type[Document], ...],
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _REAL_PLAYWRIGHT_CACHE)
    orders = await _seed_data()
    first_id = str(orders[0].id)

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
        models=ux_models,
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
            page = await browser.new_page(
                viewport={"width": 1280, "height": 900}
            )
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # --- 3. Sidebar (i) popover must NOT overlap customers/orders links
            await page.goto(f"{base_url}/?key={key}")
            await page.wait_for_load_state("networkidle")

            info_btn = page.locator(".nav-info-btn").first
            await info_btn.click()
            info_pop = page.locator(".nav-info-pop").first
            await info_pop.wait_for(state="visible")
            pop_box = await info_pop.bounding_box()
            assert pop_box is not None
            for link_name in ("customers", "orders"):
                link_loc = page.locator(
                    f'.sidebar a.nav-link:has-text("{link_name}")'
                ).first
                link_box = await link_loc.bounding_box()
                assert link_box is not None
                overlaps = not (
                    pop_box["x"] + pop_box["width"] <= link_box["x"] + 1
                    or link_box["x"] + link_box["width"] <= pop_box["x"] + 1
                    or pop_box["y"] + pop_box["height"] <= link_box["y"] + 1
                    or link_box["y"] + link_box["height"] <= pop_box["y"] + 1
                )
                assert not overlaps, (
                    f"Sidebar (i) popover overlaps {link_name}: "
                    f"pop={pop_box}, link={link_box}"
                )
            await info_btn.click()

            # --- 10. Top Searchbox: live suggestions + inline not-found feedback
            search_input = page.locator(".search input")
            await search_input.click()
            await search_input.fill("ord")
            suggest = page.locator(".search-suggest")
            await suggest.wait_for(state="visible")
            assert "orders" in (await suggest.inner_text()).lower()

            await search_input.fill("definitely_no_such_collection_xyz")
            await search_input.press("Enter")
            feedback = page.locator(".search-feedback")
            await feedback.wait_for(state="visible")
            assert "No matching collection or document ID" in (
                await feedback.inner_text()
            )

            # --- 9. Assistant drawer: close (x) button, Escape closes, no dangling comma
            await page.locator("#chat-toggle").click()
            chat_panel = page.locator("#chat")
            await chat_panel.wait_for(state="visible")
            close_btn = page.locator("#chat [data-chat-close]")
            await close_btn.wait_for(state="visible")

            chat_notice = page.locator("#chat .chat-notice").first
            if await chat_notice.count() > 0:
                display = await chat_notice.evaluate(
                    "el => getComputedStyle(el).display"
                )
                assert display == "block", (
                    f"Expected chat-notice display:block to avoid dangling comma, got {display}"
                )

            await close_btn.click()
            assert await chat_panel.is_hidden()

            # Re-open and test Escape closes it
            await page.locator("#chat-toggle").click()
            await chat_panel.wait_for(state="visible")
            await page.keyboard.press("Escape")
            assert await chat_panel.is_hidden()

            # --- 1. Query UX rework (#1390): no PIPELINE AS IT RUNS, Saved queries
            # dropdown anchored below button, Profile card unclipped, List|JSON|Table
            # switcher defaulting to List, and 12+ columns never overlap in Table view
            await page.goto(f"{base_url}/c/orders/query?key={key}")
            await page.wait_for_load_state("networkidle")

            # No "Pipeline as it runs" panel
            assert await page.locator("text=Pipeline as it runs").count() == 0

            # Right-side Profile of a field card fits inside 1280px viewport
            side_card = page.locator(".query-side .side-card").first
            await side_card.wait_for(state="visible")
            side_box = await side_card.bounding_box()
            assert side_box is not None
            assert side_box["x"] + side_box["width"] <= 1280, (
                f"Profile card clipped off right edge: {side_box}"
            )

            # Saved queries rename & dropdown anchored directly below button
            saved_btn = page.locator(
                '.query-head summary.btn:has-text("Saved queries")'
            )
            await saved_btn.wait_for(state="visible")
            assert (
                await page.locator(
                    '.query-head summary.btn:has-text("Recipes")'
                ).count()
                == 0
            )
            btn_box = await saved_btn.bounding_box()
            assert btn_box is not None
            await saved_btn.click()
            saved_menu = page.locator(
                ".query-head details[open] .adder-form.drop.menu"
            )
            await saved_menu.wait_for(state="visible")
            menu_box = await saved_menu.bounding_box()
            assert menu_box is not None
            assert (
                btn_box["y"] + btn_box["height"] - 2
                <= menu_box["y"]
                <= btn_box["y"] + btn_box["height"] + 20
            ), (
                f"Saved queries menu not directly below button: btn={btn_box}, menu={menu_box}"
            )
            assert menu_box["x"] >= 0
            assert menu_box["x"] + menu_box["width"] <= 1280
            assert menu_box["y"] + menu_box["height"] <= 900, (
                f"Saved queries menu overflows viewport bottom: {menu_box}"
            )
            await saved_btn.click()

            # Run pure MQL default -> List view by default, then switch JSON -> Table
            await page.locator('button[name="mode"][value="run"]').click()
            await page.wait_for_load_state("networkidle")
            await page.locator(
                "#query-doc-list .doc-card .kv-root"
            ).first.wait_for(state="visible")
            await page.locator('.query-status .seg a:has-text("JSON")').click()
            await page.wait_for_load_state("networkidle")
            await page.locator(
                "#query-doc-list .doc-card .j-root"
            ).first.wait_for(state="visible")
            await page.locator(
                '.query-status .seg a:has-text("Table")'
            ).click()
            await page.wait_for_load_state("networkidle")
            answer = page.locator(".query-answer")
            await answer.wait_for(state="visible")
            overflow_x = await answer.evaluate(
                "el => getComputedStyle(el).overflowX"
            )
            assert overflow_x in ("auto", "scroll"), (
                f"Expected query-answer overflow-x auto/scroll, got {overflow_x}"
            )
            head_spans = page.locator(".query-answer .schema-head > span")
            span_count = await head_spans.count()
            assert span_count >= 10
            boxes = [
                await head_spans.nth(i).bounding_box()
                for i in range(span_count)
            ]
            for i in range(len(boxes) - 1):
                cur = boxes[i]
                nxt = boxes[i + 1]
                assert cur is not None
                assert nxt is not None
                assert cur["width"] >= 40, f"Column {i} too narrow: {cur}"
                assert cur["x"] + cur["width"] <= nxt["x"] + 2, (
                    f"Query header columns {i} and {i + 1} overlap: {cur} vs {nxt}"
                )

            # --- 2. Schema tab: TYPES never overlaps PRESENT, BEANIE MODEL not clipped
            await page.goto(f"{base_url}/c/orders/schema?key={key}")
            await page.wait_for_load_state("networkidle")
            schema_rows = page.locator(".schema-card .schema-row")
            row_count = await schema_rows.count()
            assert row_count >= 5
            for i in range(row_count):
                row = schema_rows.nth(i)
                types_loc = row.locator(".schema-types")
                present_loc = row.locator(".present")
                if (
                    await types_loc.count() == 0
                    or await present_loc.count() == 0
                ):
                    continue
                t_box = await types_loc.bounding_box()
                p_box = await present_loc.bounding_box()
                assert t_box is not None
                assert p_box is not None
                assert t_box["x"] + t_box["width"] <= p_box["x"] + 1, (
                    f"Schema row {i} TYPES overlaps PRESENT: {t_box} vs {p_box}"
                )
                text_loc = row.locator(".schema-types-text")
                if await text_loc.count() > 0:
                    txt_box = await text_loc.bounding_box()
                    assert txt_box is not None
                    assert txt_box["x"] + txt_box["width"] <= p_box["x"] + 1, (
                        f"Schema row {i} types-text overflows into PRESENT: {txt_box} vs {p_box}"
                    )

            model_card = page.locator(".model-card")
            model_code = page.locator("#model-code")
            mc_box = await model_card.bounding_box()
            code_box = await model_code.bounding_box()
            assert mc_box is not None
            assert code_box is not None
            assert (
                code_box["x"] + code_box["width"]
                <= mc_box["x"] + mc_box["width"] + 2
            )
            code_overflow = await model_code.evaluate(
                "el => getComputedStyle(el).overflowX"
            )
            assert code_overflow in ("auto", "scroll")

            # --- 4. Table view: no dead vertical gap & sticky open-col opaque
            await page.goto(f"{base_url}/c/orders?view=table&key={key}")
            await page.wait_for_load_state("networkidle")
            table_card = page.locator(".table-card")
            table_el = page.locator(".table-card .table")
            tc_box = await table_card.bounding_box()
            tb_box = await table_el.bounding_box()
            assert tc_box is not None
            assert tb_box is not None
            assert tc_box["height"] <= tb_box["height"] + 40, (
                f"Table card has excessive vertical dead gap: card={tc_box['height']} vs table={tb_box['height']}"
            )
            th_open_bg = await page.locator("th.open-col").evaluate(
                "el => getComputedStyle(el).backgroundColor"
            )
            assert th_open_bg != "rgba(0, 0, 0, 0)", (
                "Sticky th.open-col background must be opaque"
            )

            # --- 5 & 8. Document Detail: aligned type badges, close edit pencil, diff styling
            await page.goto(f"{base_url}/c/orders/d/{first_id}?key={key}")
            await page.wait_for_load_state("networkidle")
            top_type = await page.locator(
                ".doc-row.fd-0 .doc-type"
            ).first.bounding_box()
            nested_type = await page.locator(
                ".doc-row.fd-1 .doc-type"
            ).first.bounding_box()
            assert top_type is not None
            assert nested_type is not None
            assert abs(top_type["x"] - nested_type["x"]) <= 1.5, (
                f"Nested .doc-type not aligned with top-level: {top_type['x']} vs {nested_type['x']}"
            )

            # Pencil placement: close to value, not 500px+ away at far right
            status_row = page.locator('.doc-row[data-field="status"]')
            val_box = await status_row.locator(".doc-value").bounding_box()
            pencil_loc = status_row.locator("[data-inline-pencil]")
            pencil_box = await pencil_loc.bounding_box()
            assert val_box is not None
            assert pencil_box is not None
            assert pencil_box["x"] - (val_box["x"] + val_box["width"]) < 40, (
                f"Inline pencil too far from value: val={val_box}, pencil={pencil_box}"
            )

            # Inline edit diff styling
            await status_row.hover()
            await pencil_loc.click()
            editor_input = status_row.locator(".inline-input")
            await editor_input.fill("shipped")
            await editor_input.press("Enter")
            old_el = status_row.locator(".inline-old")
            await old_el.wait_for(state="visible")
            text_dec = await old_el.evaluate(
                "el => getComputedStyle(el).textDecorationLine"
            )
            assert "line-through" in text_dec

            # --- 8c. Inside-page: top Back to document button & underlined breadcrumbs
            await page.goto(
                f"{base_url}/c/orders/d/{first_id}/in?path=items&key={key}"
            )
            await page.wait_for_load_state("networkidle")
            back_btn = page.locator('a:has-text("Back to document")').first
            await back_btn.wait_for(state="visible")
            back_box = await back_btn.bounding_box()
            tbl_box = await page.locator("table.table").first.bounding_box()
            assert back_box is not None
            assert tbl_box is not None
            assert back_box["y"] < tbl_box["y"]

            # --- 7. Notebook cell Run button visible without hover and not overlapping editor
            await page.goto(f"{base_url}/notebook?key={key}")
            await page.wait_for_load_state("networkidle")
            run_btn = page.locator(
                '.nb-cell .nb-bar button[type="submit"]'
            ).first
            await run_btn.wait_for(state="visible")
            run_opacity = float(
                await run_btn.evaluate(
                    "el => getComputedStyle(el.closest('.nb-bar')).opacity"
                )
            )
            assert run_opacity > 0.3, (
                f"Notebook Run bar must be visible at rest without hover, got opacity={run_opacity}"
            )
            tools_opacity = float(
                await page.locator(".nb-cell .nb-tools").first.evaluate(
                    "el => getComputedStyle(el).opacity"
                )
            )
            assert tools_opacity > 0.3, (
                f"Notebook cell tools must be visible at rest without hover, got opacity={tools_opacity}"
            )
            run_box = await run_btn.bounding_box()
            editor_box = await page.locator(
                ".nb-cell textarea.nb-code"
            ).first.bounding_box()
            assert run_box is not None
            assert editor_box is not None
            overlaps_editor = not (
                run_box["x"] + run_box["width"] <= editor_box["x"] + 1
                or editor_box["x"] + editor_box["width"] <= run_box["x"] + 1
                or run_box["y"] + run_box["height"] <= editor_box["y"] + 1
                or editor_box["y"] + editor_box["height"] <= run_box["y"] + 1
            )
            assert not overlaps_editor, (
                f"Run button overlaps code editor: run={run_box}, editor={editor_box}"
            )

            await browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)

    assert console_errors == [], f"Browser console errors: {console_errors}"
    assert page_errors == [], f"Browser page errors: {page_errors}"
