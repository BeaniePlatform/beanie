"""Feature and real Chromium Playwright E2E tests for Decision #1395:
Query tab with Find | Aggregate | Update mode selector, Visual Explain with
real executionStats timing, and transactional Pydantic-validated Update mode.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from decimal import Decimal
from html import unescape
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from pydantic import Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode, RunMode
from beanie.fields import Sensitive
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, open_admin_client
from tests.support.database import init_on, require_replica_set, server_dsn
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

_REAL_PLAYWRIGHT_CACHE = os.environ.get(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path.home() / ".cache" / "ms-playwright"),
)
CSRF_HEADERS = {"X-CSRF-Token": csrf_token(KEY)}


class QueryModeOrder(Document):
    order_no: str
    status: str
    qty: int = Field(gt=0)
    total: Decimal
    secret_note: Sensitive[str] = "classified"

    class Settings:
        name = "qm_orders"


MODELS: tuple[type[Document], ...] = (QueryModeOrder,)


@pytest.fixture
async def qm_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


async def _seed_orders(db: AsyncDatabase[Any]) -> list[QueryModeOrder]:
    docs: list[QueryModeOrder] = []
    for idx in range(6):
        doc = QueryModeOrder(
            order_no=f"QM-{idx:03d}",
            status="paid" if idx < 4 else "pending",
            qty=idx + 1,
            total=Decimal("50.00") + Decimal(idx * 10),
        )
        await doc.insert()
        docs.append(doc)
    await db["qm_orders"].create_index("status")
    return docs


# ---------------------------------------------- 1. Tab label & mode selector


async def test_query_tab_label_and_mode_selector_permissions(
    scratch_db: AsyncDatabase[Any],
    qm_models: tuple[type[Document], ...],
) -> None:
    await _seed_orders(scratch_db)

    # Write-capable user (Mode.FULL) sees Query tab and Find | Aggregate | Update
    full_cfg = AdminConfig(run=RunMode.LOCAL, key=KEY, mode=Mode.FULL)
    async with open_admin_client(
        scratch_db, full_cfg, models=qm_models
    ) as client:
        html = (await client.get("/c/qm_orders/query")).text
        tabs_html = html.split('<nav class="tabs"')[1].split("</nav>")[0]
        assert ">Query<" in tabs_html
        assert ">Aggregation<" not in tabs_html
        assert "/c/qm_orders/query" in tabs_html

        mode_nav = html.split('class="seg query-mode-seg"')[1].split("</nav>")[
            0
        ]
        assert ">Find<" in mode_nav
        assert ">Aggregate<" in mode_nav
        assert ">Update<" in mode_nav
        assert "style=" not in html

    # Read-only user (Mode.READ_ONLY) sees Find | Aggregate only, NEVER Update,
    # and POSTing to /c/qm_orders/query/update is strictly refused with 403.
    ro_cfg = AdminConfig(run=RunMode.LOCAL, key=KEY, mode=Mode.READ_ONLY)
    async with open_admin_client(
        scratch_db, ro_cfg, models=qm_models
    ) as ro_client:
        ro_html = (await ro_client.get("/c/qm_orders/query")).text
        ro_mode_nav = ro_html.split('class="seg query-mode-seg"')[1].split(
            "</nav>"
        )[0]
        assert ">Find<" in ro_mode_nav
        assert ">Aggregate<" in ro_mode_nav
        assert ">Update<" not in ro_mode_nav

        get_update = await ro_client.get("/c/qm_orders/query?qmode=update")
        assert get_update.status_code == 403

        post_update = await ro_client.post(
            "/c/qm_orders/query/update",
            data={
                "filter": json.dumps({"status": "pending"}),
                "update": json.dumps({"$set": {"status": "paid"}}),
                "action": "run",
            },
            headers=CSRF_HEADERS,
        )
        assert post_update.status_code == 403
        # Ensure DB was not modified
        assert (
            await scratch_db["qm_orders"].count_documents(
                {"status": "pending"}
            )
            == 2
        )


# ----------------------------------------- 2. Find mode & Visual Explain


async def test_find_mode_filter_sort_limit_and_visual_explain(
    scratch_db: AsyncDatabase[Any],
    qm_models: tuple[type[Document], ...],
) -> None:
    await _seed_orders(scratch_db)
    cfg = AdminConfig(run=RunMode.LOCAL, key=KEY, mode=Mode.FULL)
    async with open_admin_client(scratch_db, cfg, models=qm_models) as client:
        # Fresh open defaults to Find mode with {} and limit 20
        fresh = (await client.get("/c/qm_orders/query")).text
        assert 'name="sort"' in fresh
        assert 'name="limit"' in fresh

        # Run Find with filter + sort + limit
        run_resp = await client.get(
            "/c/qm_orders/query",
            params={
                "qmode": "find",
                "q": json.dumps({"status": "paid"}),
                "sort": json.dumps({"qty": -1}),
                "limit": "2",
                "mode": "run",
            },
        )
        assert run_resp.status_code == 200
        run_html = run_resp.text
        assert "2 rows" in run_html
        # Highest qty among paid (idx 0..3 -> qty 1..4) are QM-003 (qty 4) and QM-002 (qty 3)
        assert "QM-003" in run_html
        assert "QM-002" in run_html
        assert "QM-000" not in run_html

        # Visual Explain on Find (indexed filter + unindexed sort -> IXSCAN + in-memory sort)
        plan_resp = await client.get(
            "/c/qm_orders/query",
            params={
                "qmode": "find",
                "q": json.dumps({"status": "paid"}),
                "sort": json.dumps({"qty": -1}),
                "limit": "2",
                "mode": "plan",
            },
        )
        assert plan_resp.status_code == 200
        plan_html = plan_resp.text
        assert 'class="explain-card"' in plan_html
        assert "IXSCAN" in plan_html
        assert "status_1" in plan_html
        assert "ms" in plan_html
        assert "examined" in plan_html
        assert "returned" in plan_html
        assert "In-memory sort" in plan_html
        assert 'class="explain-stages"' in plan_html
        assert 'id="explain-raw-json"' in plan_html
        assert "executionStats" in plan_html
        assert "style=" not in plan_html


# ----------------------------------------- 3. Aggregate mode Visual Explain


async def test_aggregate_mode_visual_explain(
    scratch_db: AsyncDatabase[Any],
    qm_models: tuple[type[Document], ...],
) -> None:
    await _seed_orders(scratch_db)
    cfg = AdminConfig(run=RunMode.LOCAL, key=KEY, mode=Mode.READ_ONLY)
    async with open_admin_client(scratch_db, cfg, models=qm_models) as client:
        # Read-only user can run Visual Explain on Aggregate (COLLSCAN case)
        pipeline = [
            {"$match": {"qty": {"$gte": 2}}},
            {"$group": {"_id": "$status", "count": {"$sum": 1}}},
        ]
        resp = await client.get(
            "/c/qm_orders/query",
            params={
                "qmode": "aggregate",
                "q": json.dumps(pipeline),
                "mode": "plan",
            },
        )
        assert resp.status_code == 200
        html = resp.text
        assert 'class="explain-card"' in html
        assert "COLLSCAN" in html
        assert "None (full collection scan)" in html
        assert "ms" in html
        assert "examined" in html
        assert "returned" in html
        assert 'class="explain-stages"' in html
        assert 'id="explain-raw-json"' in html
        assert "style=" not in html


# --------------------------- 4. Transactional Model-Validated Update mode


@pytest.mark.replica_set
async def test_update_mode_preview_atomic_commit_and_rollback(
    scratch_db: AsyncDatabase[Any],
    qm_models: tuple[type[Document], ...],
) -> None:
    await require_replica_set(scratch_db.client)
    docs = await _seed_orders(scratch_db)
    cfg = AdminConfig(run=RunMode.LOCAL, key=KEY, mode=Mode.FULL)
    async with open_admin_client(scratch_db, cfg, models=qm_models) as client:
        # 4a. Preview shows matched count & sample IDs without mutating DB
        preview = await client.post(
            "/c/qm_orders/query/update",
            data={
                "filter": json.dumps({"status": "pending"}),
                "update": json.dumps({"$set": {"status": "shipped"}}),
                "action": "preview",
            },
            headers=CSRF_HEADERS,
        )
        assert preview.status_code == 200
        assert "2" in preview.text
        assert str(docs[4].id) in preview.text
        assert (
            await scratch_db["qm_orders"].count_documents(
                {"status": "pending"}
            )
            == 2
        )

        # 4b. Valid $set updates matching docs atomically & logs edit-log entry with via="panel"
        applied = await client.post(
            "/c/qm_orders/query/update",
            data={
                "filter": json.dumps({"status": "pending"}),
                "update": json.dumps({"$set": {"status": "shipped"}}),
                "action": "run",
            },
            headers=CSRF_HEADERS,
        )
        assert applied.status_code == 200
        assert (
            await scratch_db["qm_orders"].count_documents(
                {"status": "shipped"}
            )
            == 2
        )
        assert (
            await scratch_db["qm_orders"].count_documents(
                {"status": "pending"}
            )
            == 0
        )
        journal = client.app.state.admin.journal
        assert journal is not None
        entries = await journal.entries("qm_orders", docs[4].id)
        done_updates = [
            e for e in entries if e.action == "update" and e.status == "done"
        ]
        assert done_updates
        assert done_updates[0].via == "panel"
        assert done_updates[0].affected == 2

        # 4c. Invalid $set violating Pydantic validation (qty <= 0 / string into int)
        # MUST roll back the entire MongoDB transaction leaving ALL documents unchanged!
        bad_resp = await client.post(
            "/c/qm_orders/query/update",
            data={
                "filter": json.dumps({"status": "paid"}),
                "update": json.dumps({"$set": {"qty": "not-an-int"}}),
                "action": "run",
            },
            headers=CSRF_HEADERS,
        )
        assert bad_resp.status_code == 400
        bad_text = unescape(bad_resp.text)
        assert "rolled back" in bad_text.lower()
        assert "notice-danger" in bad_resp.text
        # Verify EVERY paid document still has its original integer qty!
        paid_docs = (
            await scratch_db["qm_orders"].find({"status": "paid"}).to_list()
        )
        assert len(paid_docs) == 4
        assert all(
            isinstance(d["qty"], int) and d["qty"] > 0 for d in paid_docs
        )

        # Also test partial failure: $inc qty by -2 makes doc 0 (qty=1 -> -1, invalid gt=0)
        # while docs 1..3 would be valid (>= 0..2). Entire transaction MUST roll back!
        partial_resp = await client.post(
            "/c/qm_orders/query/update",
            data={
                "filter": json.dumps({"status": "paid"}),
                "update": json.dumps({"$inc": {"qty": -2}}),
                "action": "run",
            },
            headers=CSRF_HEADERS,
        )
        assert partial_resp.status_code == 400
        partial_text = unescape(partial_resp.text)
        assert str(docs[0].id) in partial_text
        assert "rolled back" in partial_text.lower()
        paid_after = (
            await scratch_db["qm_orders"].find({"status": "paid"}).to_list()
        )
        assert sorted(d["qty"] for d in paid_after) == [1, 2, 3, 4]

        # 4d. Sensitive field update is refused
        sens_resp = await client.post(
            "/c/qm_orders/query/update",
            data={
                "filter": json.dumps({"status": "paid"}),
                "update": json.dumps({"$set": {"secret_note": "leaked"}}),
                "action": "run",
            },
            headers=CSRF_HEADERS,
        )
        assert sens_resp.status_code == 400
        assert "sensitive" in unescape(sens_resp.text).lower()
        assert (
            await scratch_db["qm_orders"].count_documents(
                {"secret_note": "leaked"}
            )
            == 0
        )


# --------------------------- 4b. Find Skip & Update Sort/Skip/Limit (#1397)


async def test_find_mode_skip_and_visual_explain(
    scratch_db: AsyncDatabase[Any],
    qm_models: tuple[type[Document], ...],
) -> None:
    await _seed_orders(scratch_db)
    cfg = AdminConfig(run=RunMode.LOCAL, key=KEY, mode=Mode.FULL)
    async with open_admin_client(scratch_db, cfg, models=qm_models) as client:
        fresh = (await client.get("/c/qm_orders/query")).text
        assert 'name="skip"' in fresh
        assert "style=" not in fresh

        # Paid docs sorted by qty desc: QM-003 (4), QM-002 (3), QM-001 (2), QM-000 (1).
        # skip=1, limit=2 -> QM-002 and QM-001 only.
        run_resp = await client.get(
            "/c/qm_orders/query",
            params={
                "qmode": "find",
                "q": json.dumps({"status": "paid"}),
                "sort": json.dumps({"qty": -1}),
                "skip": "1",
                "limit": "2",
                "mode": "run",
            },
        )
        assert run_resp.status_code == 200
        run_html = run_resp.text
        assert "2 rows" in run_html
        assert "QM-002" in run_html
        assert "QM-001" in run_html
        assert "QM-003" not in run_html
        assert "QM-000" not in run_html

        # Visual Explain honors $skip in the pipeline
        plan_resp = await client.get(
            "/c/qm_orders/query",
            params={
                "qmode": "find",
                "q": json.dumps({"status": "paid"}),
                "sort": json.dumps({"qty": -1}),
                "skip": "1",
                "limit": "2",
                "mode": "plan",
            },
        )
        assert plan_resp.status_code == 200
        plan_html = plan_resp.text
        assert 'class="explain-card"' in plan_html
        assert "$skip" in plan_html
        assert "style=" not in plan_html


@pytest.mark.replica_set
async def test_update_mode_sort_skip_limit_preview_commit_and_rollback(
    scratch_db: AsyncDatabase[Any],
    qm_models: tuple[type[Document], ...],
) -> None:
    await require_replica_set(scratch_db.client)
    docs = await _seed_orders(scratch_db)
    cfg = AdminConfig(run=RunMode.LOCAL, key=KEY, mode=Mode.FULL)
    async with open_admin_client(scratch_db, cfg, models=qm_models) as client:
        upd_page = (await client.get("/c/qm_orders/query?qmode=update")).text
        assert 'name="sort"' in upd_page
        assert 'name="skip"' in upd_page
        assert 'name="limit"' in upd_page
        assert "style=" not in upd_page

        # Paid docs by total desc: docs[3] (80), docs[2] (70), docs[1] (60), docs[0] (50).
        # sort={"total": -1}, skip=1, limit=1 -> ONLY docs[2] (QM-002)!
        preview = await client.post(
            "/c/qm_orders/query/update",
            data={
                "filter": json.dumps({"status": "paid"}),
                "update": json.dumps({"$set": {"status": "vip"}}),
                "sort": json.dumps({"total": -1}),
                "skip": "1",
                "limit": "1",
                "action": "preview",
            },
            headers=CSRF_HEADERS,
        )
        assert preview.status_code == 200
        assert "1 matching documents" in preview.text
        assert str(docs[2].id) in preview.text
        assert str(docs[3].id) not in preview.text
        assert str(docs[1].id) not in preview.text
        assert (
            await scratch_db["qm_orders"].count_documents({"status": "vip"})
            == 0
        )

        # Run updates ONLY docs[2], leaving all other docs untouched
        applied = await client.post(
            "/c/qm_orders/query/update",
            data={
                "filter": json.dumps({"status": "paid"}),
                "update": json.dumps({"$set": {"status": "vip"}}),
                "sort": json.dumps({"total": -1}),
                "skip": "1",
                "limit": "1",
                "action": "run",
            },
            headers=CSRF_HEADERS,
        )
        assert applied.status_code == 200
        assert "Updated 1 of 1 matched documents." in applied.text
        vip_docs = (
            await scratch_db["qm_orders"].find({"status": "vip"}).to_list()
        )
        assert [d["_id"] for d in vip_docs] == [docs[2].id]
        assert (
            await scratch_db["qm_orders"].count_documents({"status": "paid"})
            == 3
        )
        assert (
            await scratch_db["qm_orders"].count_documents(
                {"status": "pending"}
            )
            == 2
        )

        # Validation failure rolls back cleanly leaving the targeted doc untouched
        bad_resp = await client.post(
            "/c/qm_orders/query/update",
            data={
                "filter": json.dumps({"status": "paid"}),
                "update": json.dumps({"$set": {"qty": -5}}),
                "sort": json.dumps({"total": -1}),
                "skip": "1",
                "limit": "1",
                "action": "run",
            },
            headers=CSRF_HEADERS,
        )
        assert bad_resp.status_code == 400
        assert "rolled back" in unescape(bad_resp.text).lower()
        paid_after = (
            await scratch_db["qm_orders"].find({"status": "paid"}).to_list()
        )
        assert sorted(d["qty"] for d in paid_after) == [1, 2, 4]


# ------------------------------------- 5. Real Chromium Playwright E2E test


async def test_query_modes_and_visual_explain_in_chromium(
    scratch_db: AsyncDatabase[Any],
    qm_models: tuple[type[Document], ...],
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _REAL_PLAYWRIGHT_CACHE)
    await _seed_orders(scratch_db)

    sock = socket.socket()
    sock.bind((LOCALHOST, 0))
    port = sock.getsockname()[1]
    sock.close()

    key = "k" * 32
    base_url = f"http://{LOCALHOST}:{port}"
    app = create_admin_app(
        AdminConfig(run=RunMode.LOCAL, key=key, mode=Mode.FULL),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=qm_models,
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
                viewport={"width": 1280, "height": 800}
            )
            page = await context.new_page()
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # Open Query tab -> Find mode default
            await page.goto(f"{base_url}/c/qm_orders/query?key={key}")
            await page.wait_for_load_state("networkidle")

            # Tab label is "Query"
            active_tab = await page.locator(
                "nav.tabs a.tab.active"
            ).inner_text()
            assert active_tab.strip() == "Query"

            # Find mode -> Explain -> Visual Explain KPI strip + stage cards visible, zero overflow
            await page.locator('textarea[name="q"]').fill('{"status": "paid"}')
            await page.locator('button[name="mode"][value="plan"]').click()
            await page.wait_for_load_state("networkidle")
            await page.locator(".explain-card").wait_for(state="visible")
            await page.locator(".explain-kpis").wait_for(state="visible")
            await page.locator(
                ".explain-stages .explain-stage"
            ).first.wait_for(state="visible")
            assert "IXSCAN" in (
                await page.locator(".explain-card").inner_text()
            )
            dims = await page.evaluate(
                "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })"
            )
            assert dims["sw"] <= dims["iw"], (
                f"Overflow on Find Explain: {dims}"
            )

            # Switch to Aggregate mode -> Explain
            await page.locator(
                '.query-mode-seg a:has-text("Aggregate")'
            ).click()
            await page.locator(
                '.query-card-title:has-text("Pipeline")'
            ).wait_for(state="visible")
            await page.locator('button[name="mode"][value="plan"]').click()
            await page.locator(".explain-card").wait_for(state="visible")
            dims_agg = await page.evaluate(
                "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })"
            )
            assert dims_agg["sw"] <= dims_agg["iw"], (
                f"Overflow on Aggregate Explain: {dims_agg}"
            )

            # Switch to Update mode -> Preview + Run
            await page.locator('.query-mode-seg a:has-text("Update")').click()
            await page.locator('textarea[name="filter"]').wait_for(
                state="visible"
            )
            await page.locator('textarea[name="filter"]').fill(
                '{"status": "pending"}'
            )
            await page.locator('textarea[name="update"]').fill(
                '{"$set": {"status": "shipped"}}'
            )
            await page.locator(
                'button[name="action"][value="preview"]'
            ).click()
            await page.wait_for_load_state("networkidle")
            preview_card = page.locator(".update-preview")
            await preview_card.wait_for(state="visible")
            assert "2" in (await preview_card.inner_text())

            await page.locator('button[name="action"][value="run"]').click()
            await page.wait_for_load_state("networkidle")
            result_notice = page.locator(".notice-ok, .update-result").first
            await result_notice.wait_for(state="visible")
            assert "2" in (await result_notice.inner_text())
            dims_upd = await page.evaluate(
                "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })"
            )
            assert dims_upd["sw"] <= dims_upd["iw"], (
                f"Overflow on Update result: {dims_upd}"
            )

            await context.close()
            await browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)

    assert console_errors == [], f"Browser console errors: {console_errors}"
    assert page_errors == [], f"Browser page errors: {page_errors}"
