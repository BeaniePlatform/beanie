"""Real-browser Playwright Chromium E2E tests for Admin Query, Analysis,
Notebook local mode, and Server-mode RBAC & readiness guards (BT-316).
"""

from __future__ import annotations

import asyncio
import os
import pwd
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from pydantic import Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode, NotebookMode, RunMode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.fields import Link
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig, create_admin_app
from tests.support.admin import KEY, SERVER_SECRET
from tests.support.database import init_on, server_dsn
from tests.support.servers import LOCALHOST, closed_port

if TYPE_CHECKING:
    from playwright.async_api import Page

pytestmark = pytest.mark.feature

async_playwright = pytest.importorskip("playwright.async_api").async_playwright

PASSWORD = "a-very-long-e2e-password"


# ------------------------------------------------------------- Module models


class CatalogProduct(Document):
    sku: str
    name: str
    price: float = Field(ge=0.0)

    class Settings:
        name = "qa_products"


class SalesOrder(Document):
    order_no: str
    status: str = "pending"
    region: str = "North"
    day: int = 1
    total: float = Field(ge=0.0)
    items: list[Link[CatalogProduct]] = Field(default_factory=list)

    class Settings:
        name = "orders"
        use_soft_delete = True


MODELS: tuple[type[Document], ...] = (CatalogProduct, SalesOrder)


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
    allowed = tuple(
        f"the server responded with a status of {code}"
        for code in expected_statuses
    )
    return [
        msg
        for msg in console_errors
        if not any(marker in msg for marker in allowed)
    ]


async def _seed_orders(db: AsyncDatabase[Any]) -> list[SalesOrder]:
    await init_on(db, *MODELS, skip_indexes=True)
    p1 = CatalogProduct(sku="P-01", name="Widget", price=50.0)
    p2 = CatalogProduct(sku="P-02", name="Gadget", price=90.0)
    await p1.insert()
    await p2.insert()

    seed_rows = [
        SalesOrder(
            order_no="SO-001",
            status="paid",
            region="North",
            day=1,
            total=80.0,
            items=[Link(p1.to_ref(), CatalogProduct)],
        ),
        SalesOrder(
            order_no="SO-002",
            status="paid",
            region="North",
            day=2,
            total=150.0,
            items=[
                Link(p1.to_ref(), CatalogProduct),
                Link(p2.to_ref(), CatalogProduct),
            ],
        ),
        SalesOrder(
            order_no="SO-003",
            status="paid",
            region="South",
            day=3,
            total=220.0,
            items=[Link(p2.to_ref(), CatalogProduct)],
        ),
        SalesOrder(
            order_no="SO-004",
            status="pending",
            region="East",
            day=4,
            total=130.0,
            items=[Link(p1.to_ref(), CatalogProduct)],
        ),
        SalesOrder(
            order_no="SO-005",
            status="pending",
            region="West",
            day=5,
            total=60.0,
            items=[Link(p2.to_ref(), CatalogProduct)],
        ),
    ]
    for row in seed_rows:
        await row.insert()
    return seed_rows


# ----------------------------------------- E2E 5: Query, Explain & Update


async def test_e2e_5_query_modes_explain_rollback_and_broken_json_recovery(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _seed_orders(scratch_db)
    app = create_admin_app(
        AdminConfig(run=RunMode.LOCAL, key=KEY, mode=Mode.FULL),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=MODELS,
    )

    async with _live_server(app) as base_url, async_playwright() as pw:
        browser = await _launch_browser(pw)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}
        )
        page = await context.new_page()
        console_errors, page_errors = _attach_error_collectors(page)
        try:
            await page.goto(
                f"{base_url}/c/orders/query?key={KEY}",
                wait_until="networkidle",
            )

            # 1. Find mode: broken JSON -> live syntax issue banner & text preserved after Run
            q_editor = page.locator('textarea[name="q"]')
            q_issue = page.locator(".query-card .editor-issue")
            broken = '{"total": '
            await q_editor.fill(broken)
            await q_issue.wait_for(state="visible")
            assert "Line 1" in await q_issue.inner_text()

            await page.locator('button[name="mode"][value="run"]').click()
            await page.wait_for_load_state("networkidle")
            await page.locator('.notice-danger[role="alert"]').first.wait_for(
                state="visible"
            )
            assert (
                await page.locator('textarea[name="q"]').input_value()
                == broken
            )

            # 2. Fix JSON -> Run -> default List results -> switch to JSON and Table
            await page.locator('textarea[name="q"]').fill(
                '{"total": {"$gt": 100}}'
            )
            await page.locator(".query-card .editor-issue").wait_for(
                state="hidden"
            )
            await page.locator('button[name="mode"][value="run"]').click()
            await page.wait_for_load_state("networkidle")

            status_text = await page.locator(".query-status").inner_text()
            assert "3 rows" in status_text
            await page.locator(".kv-root").first.wait_for(state="visible")

            result_seg = page.locator(
                'nav.seg[aria-label="How to show the results"]'
            )
            await result_seg.locator('a:has-text("JSON")').click()
            await page.wait_for_load_state("networkidle")
            await page.locator(".j-root").first.wait_for(state="visible")

            await result_seg.locator('a:has-text("Table")').click()
            await page.wait_for_load_state("networkidle")
            await page.locator(".query-answer .query-row").first.wait_for(
                state="visible"
            )

            # 3. Click Explain -> Visual Explain KPI strip + stage flow + collapsible raw JSON
            await page.locator('button[name="mode"][value="plan"]').click()
            await page.wait_for_load_state("networkidle")

            explain_card = page.locator(".explain-card")
            await explain_card.wait_for(state="visible")
            explain_text = await explain_card.inner_text()
            assert "COLLSCAN" in explain_text or "IXSCAN" in explain_text
            assert "ms" in explain_text
            assert "examined" in explain_text
            assert "returned" in explain_text
            await page.locator(
                ".explain-stages .explain-stage"
            ).first.wait_for(state="visible")

            raw_details = page.locator("details.explain-raw")
            assert await raw_details.evaluate("el => el.open") is False
            await raw_details.locator("summary").click()
            await page.locator("#explain-raw-json").wait_for(state="visible")

            # 4. Switch to Aggregate -> autocomplete `$m` shows `$match` -> run `[{"$limit": 2}]`
            await page.locator(
                '.query-mode-seg a:has-text("Aggregate")'
            ).click()
            await page.locator(
                '.query-card-title:has-text("Pipeline")'
            ).wait_for(state="visible")

            agg_editor = page.locator('textarea[name="q"]')
            agg_menu = page.locator(".query-editor-wrap .ac-menu")
            await agg_editor.click()
            await agg_editor.fill("")
            await agg_editor.type('[{"$m')
            if await agg_menu.is_hidden():
                await agg_editor.press("Control+Space")
            await agg_menu.wait_for(state="visible")
            assert (
                await agg_menu.locator(".ac-option", has_text="$match").count()
                >= 1
            )
            await agg_editor.press("Escape")

            await agg_editor.fill('[{"$limit": 2}]')
            await page.locator('button[name="mode"][value="run"]').click()
            await page.wait_for_load_state("networkidle")
            assert "2 rows" in await page.locator(".query-status").inner_text()

            # 5. Switch to Update -> Preview -> Invalid update rolls back -> Valid update commits
            await page.locator('.query-mode-seg a:has-text("Update")').click()
            filter_area = page.locator('textarea[name="filter"]')
            update_area = page.locator('textarea[name="update"]')
            await filter_area.wait_for(state="visible")

            await filter_area.fill('{"status": "pending"}')
            await update_area.fill('{"$set": {"total": "not-a-number"}}')
            await page.locator(
                'button[name="action"][value="preview"]'
            ).click()
            await page.wait_for_load_state("networkidle")

            preview = page.locator(".update-preview")
            await preview.wait_for(state="visible")
            assert "2" in await preview.inner_text()

            # Run invalid update -> transactional rollback error & MongoDB unchanged
            await page.locator('button[name="action"][value="run"]').click()
            await page.wait_for_load_state("networkidle")
            await page.locator('.notice-danger[role="alert"]').first.wait_for(
                state="visible"
            )
            assert (
                await scratch_db["orders"].count_documents(
                    {"status": "pending"}
                )
                == 2
            )

            # Run valid update -> persisted in MongoDB
            await page.locator('textarea[name="filter"]').fill(
                '{"status": "pending"}'
            )
            await page.locator('textarea[name="update"]').fill(
                '{"$set": {"status": "shipped"}}'
            )
            await page.locator('button[name="action"][value="run"]').click()
            await page.wait_for_load_state("networkidle")
            result_notice = page.locator(".update-result").first
            await result_notice.wait_for(state="visible")
            assert "2" in await result_notice.inner_text()

            assert (
                await scratch_db["orders"].count_documents(
                    {"status": "shipped"}
                )
                == 2
            )
            assert (
                await scratch_db["orders"].count_documents(
                    {"status": "pending"}
                )
                == 0
            )
        finally:
            await context.close()
            await browser.close()

    assert _non_http_status_errors(console_errors, 400, 422) == [], (
        f"JS console errors: {console_errors}"
    )
    assert page_errors == [], f"Uncaught page errors: {page_errors}"


# ----------------------------------------- E2E 6: Analysis, Charts & Drawer


async def test_e2e_6_analysis_frame_builder_in_place_edit_charts_and_drawer(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _seed_orders(scratch_db)
    app = create_admin_app(
        AdminConfig(run=RunMode.LOCAL, key=KEY, mode=Mode.FULL),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=MODELS,
    )

    async with _live_server(app) as base_url, async_playwright() as pw:
        browser = await _launch_browser(pw)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900},
            permissions=["clipboard-read", "clipboard-write"],
        )
        page = await context.new_page()
        console_errors, page_errors = _attach_error_collectors(page)
        try:
            # 1. Open Analysis on orders (with list[Link[CatalogProduct]]) -> loads with rows & no depth-16 error
            await page.goto(
                f"{base_url}/c/orders/analysis?key={KEY}",
                wait_until="networkidle",
            )
            table_text = await page.locator(".an-table").inner_text()
            assert "SO-001" in table_text
            assert "SO-005" in table_text
            body_text = await page.locator("body").inner_text()
            assert "depth" not in body_text.lower() or "16" not in body_text

            # 2. Add Filter step (`status` is `pending`), then edit it in place to `paid`
            await page.locator("details.step-add > summary").click()
            filter_box = page.locator(
                "details.step-add details.step-kind", has_text="Filter"
            )
            await filter_box.locator("> summary").click()
            await filter_box.locator('input[name="a1"]').fill("status")
            await filter_box.locator('input[name="a1"]').press("Escape")
            await filter_box.locator('select[name="a2"]').select_option("is")
            await filter_box.locator('input[name="a3"]').fill("pending")
            await filter_box.locator('button[type="submit"]').click()
            await page.wait_for_url(re.compile(r"pending"))
            await page.wait_for_load_state("networkidle")

            step0 = page.locator('.step-card[data-step-index="0"]')
            await step0.locator("summary.step-edit").click()
            await step0.locator('input[name="a3"]').fill("paid")
            await step0.locator(
                'button[type="submit"]', has_text="Save"
            ).click()
            await page.wait_for_url(re.compile(r"paid"))
            await page.wait_for_load_state("networkidle")
            assert "SO-001" in await page.locator(".an-table").inner_text()
            assert "SO-004" not in await page.locator(".an-table").inner_text()

            # 3. Add Group by `region` + `total=sum:total`
            await page.locator("details.step-add > summary").click()
            group_box = page.locator(
                "details.step-add details.step-kind", has_text="Group"
            )
            await group_box.locator("> summary").click()
            await group_box.locator('input[name="a1"]').fill("region")
            await group_box.locator('input[name="a1"]').press("Escape")
            await group_box.locator('input[name="a2"]').fill("total=sum:total")
            await group_box.locator('button[type="submit"]').click()
            await page.wait_for_url(re.compile(r"group"))
            await page.wait_for_load_state("networkidle")

            async def switch_chart(
                kind: str, *, x: str, y: str | None = None
            ) -> None:
                show_card = page.locator(".step-card", has_text="Show as")
                details = show_card.locator("details.step-kind")
                if not await details.evaluate("el => el.open"):
                    await details.locator("> summary").click()
                await show_card.locator('select[name="show"]').select_option(
                    kind
                )
                x_in = show_card.locator('input[name="x"]')
                await x_in.fill(x)
                await x_in.press("Escape")
                if y is not None:
                    y_in = show_card.locator('input[name="y"]')
                    await y_in.fill(y)
                    await y_in.press("Escape")
                await show_card.locator('button[type="submit"]').click()
                await page.wait_for_url(re.compile(rf"show={kind}"))
                await page.wait_for_load_state("networkidle")
                svg = page.locator(
                    f'figure.bc[data-beanie-chart="{kind}"] svg.bc-svg'
                )
                await svg.wait_for(state="visible")
                box = await svg.bounding_box()
                assert box is not None
                assert box["width"] > 150
                assert box["height"] > 80

            # Bar chart on grouped region vs total
            await switch_chart("bar", x="region", y="total")

            # Switch to Python tab & click Copy -> verify toast appears
            await page.locator('.an-tabs a:has-text("Python")').click()
            await page.wait_for_load_state("networkidle")
            await page.locator('[data-copy="#analysis-python"]').click()
            toast = page.locator("#toast-stack .toast.toast-ok").first
            await toast.wait_for(state="visible")
            assert "Copied" in await toast.inner_text()

            # Line and Histogram charts on ungrouped orders (day vs total, total)
            await page.goto(
                f"{base_url}/c/orders/analysis", wait_until="networkidle"
            )
            await switch_chart("line", x="day", y="total")
            await switch_chart("histogram", x="total")

            # Collapsible Fields drawer must NOT shift <h1> X-coordinate
            h1_before = await page.locator(
                "main h1.page-title"
            ).first.bounding_box()
            assert h1_before is not None
            drawer = page.locator("#analysis-fields-drawer")
            assert await drawer.evaluate("el => el.open") is False
            await drawer.locator("> summary").click()
            assert await drawer.evaluate("el => el.open") is True
            h1_after = await page.locator(
                "main h1.page-title"
            ).first.bounding_box()
            assert h1_after is not None
            assert abs(h1_after["x"] - h1_before["x"]) < 2.0, (
                h1_before,
                h1_after,
            )
        finally:
            await context.close()
            await browser.close()

    assert console_errors == [], f"JS console errors: {console_errors}"
    assert page_errors == [], f"Uncaught page errors: {page_errors}"


# ----------------------------------------- E2E 7: Notebook Local Mode


async def test_e2e_7_notebook_local_mode_overlay_and_error_recovery(
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
) -> None:
    await _seed_orders(scratch_db)
    app = create_admin_app(
        AdminConfig(
            run=RunMode.LOCAL,
            key=KEY,
            notebook_folder=str(tmp_path),
        ),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=MODELS,
    )

    async with _live_server(app) as base_url, async_playwright() as pw:
        browser = await _launch_browser(pw)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}
        )
        page = await context.new_page()
        console_errors, page_errors = _attach_error_collectors(page)
        try:
            await page.goto(
                f"{base_url}/notebook?key={KEY}", wait_until="networkidle"
            )
            if "/notebook/" not in page.url:
                await page.locator(
                    '.panel a[href*="/notebook/"]'
                ).first.click()
                await page.wait_for_load_state("networkidle")

            cell = page.locator(".nb-cell").first
            ta = cell.locator("textarea.nb-code")
            pre = cell.locator("pre.nb-code-highlight")
            await ta.wait_for(state="visible")
            await pre.wait_for(state="visible")

            # Verify <pre> and <textarea> overlap 1-to-1 (zero doubled code)
            await ta.fill("1 / 0")
            pre_box = await pre.bounding_box()
            ta_box = await ta.bounding_box()
            assert pre_box is not None
            assert ta_box is not None
            assert abs(pre_box["x"] - ta_box["x"]) < 2.0, (pre_box, ta_box)
            assert abs(pre_box["y"] - ta_box["y"]) < 2.0, (pre_box, ta_box)
            assert abs(pre_box["height"] - ta_box["height"]) < 4.0, (
                pre_box,
                ta_box,
            )

            # Run 1 / 0 -> clean traceback error output without wiping code
            await cell.locator('button:has-text("Run")').click()
            err_out = page.locator(".nb-cell .nb-err, .nb-cell .nb-pre").first
            await err_out.wait_for(state="visible", timeout=15_000)
            assert (
                "ZeroDivisionError"
                in await page.locator(".nb-cell").first.inner_text()
            )
            assert (
                await page.locator(
                    ".nb-cell textarea.nb-code"
                ).first.input_value()
            ).strip() == "1 / 0"

            # Replace with 1 + 1 -> Run -> verify 2 output
            ta_after = page.locator(".nb-cell textarea.nb-code").first
            await ta_after.fill("1 + 1")
            await page.locator('.nb-cell button:has-text("Run")').first.click()
            out_pre = page.locator(".nb-cell .nb-pre").first
            await out_pre.wait_for(state="visible", timeout=15_000)
            for _ in range(50):
                if (await out_pre.inner_text()).strip() == "2":
                    break
                await asyncio.sleep(0.1)
            assert (await out_pre.inner_text()).strip() == "2"
        finally:
            await context.close()
            await browser.close()

    assert console_errors == [], f"JS console errors: {console_errors}"
    assert page_errors == [], f"Uncaught page errors: {page_errors}"


# ----------------------------------------- E2E 8: Server-Mode RBAC & Guard


async def test_e2e_8_server_mode_rbac_and_unconfigured_notebook_guard(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _seed_orders(scratch_db)

    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_user(
        "admin_user", [ADMINISTRATOR.name], password=PASSWORD
    )
    ro_role = AccessRole(
        name="readonly_analysts",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.NOTEBOOK},
        notebook_login="missing_ro",
    )
    await accounts.create_role(ro_role)
    await accounts.create_user(
        "reader_user", ["readonly_analysts"], password=PASSWORD
    )

    app = create_admin_app(
        AdminConfig(
            run=RunMode.SERVER,
            secret=SERVER_SECRET,
            secure_cookies=False,
            notebook=NotebookMode.CONTAINER,
            notebook_image="own",
            notebook_runner=f"http://{LOCALHOST}:{closed_port()}",
            notebook_runner_token="r" * 40,
            notebook_gateway=f"{LOCALHOST}:{closed_port()}",
            notebook_gateway_token="g" * 40,
            notebook_logins={"other_ro": False},
        ),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=MODELS,
    )

    async with _live_server(app) as base_url, async_playwright() as pw:
        browser = await _launch_browser(pw)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}
        )
        page = await context.new_page()
        console_errors, page_errors = _attach_error_collectors(page)
        try:
            # 1. Log in via real browser login form as Read-Only user
            await page.goto(f"{base_url}/login", wait_until="networkidle")
            await page.locator('input[name="username"]').fill("reader_user")
            await page.locator('input[name="password"]').fill(PASSWORD)
            await page.locator(
                'button[type="submit"]:has-text("Log in")'
            ).click()
            await page.locator("nav.sidebar").wait_for(state="visible")
            assert "/login" not in page.url

            # 2. Query page: Find & Aggregate shown, Update hidden
            await page.goto(
                f"{base_url}/c/orders/query", wait_until="networkidle"
            )
            mode_nav = page.locator("nav.query-mode-seg")
            await mode_nav.wait_for(state="visible")
            assert await mode_nav.locator('a:has-text("Find")').count() == 1
            assert (
                await mode_nav.locator('a:has-text("Aggregate")').count() == 1
            )
            assert await mode_nav.locator('a:has-text("Update")').count() == 0

            # 3. Documents page: inline edit pencils are absent
            await page.goto(f"{base_url}/c/orders", wait_until="networkidle")
            await page.locator("#doc-list article.doc-card").first.wait_for(
                state="visible"
            )
            assert await page.locator("[data-inline-pencil]").count() == 0

            # 4. /notebook: upfront setup banner shown & New notebook button disabled
            await page.goto(f"{base_url}/notebook", wait_until="networkidle")
            banner = page.locator(".nb-setup-callout")
            await banner.wait_for(state="visible")
            assert "readonly_analysts" in await banner.inner_text()
            new_nb_btn = page.locator(
                'button:has-text("New notebook"), [aria-disabled="true"]'
            ).first
            await new_nb_btn.wait_for(state="visible")
            assert await new_nb_btn.is_disabled() or (
                await new_nb_btn.get_attribute("aria-disabled") == "true"
            )
        finally:
            await context.close()
            await browser.close()

    assert console_errors == [], f"JS console errors: {console_errors}"
    assert page_errors == [], f"Uncaught page errors: {page_errors}"
