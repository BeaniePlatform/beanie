"""Tests for Analysis editable steps, date/datetime filter coercion, and no spurious _deleted_at warning."""

from __future__ import annotations

import datetime as dt
import os
import re
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
import uvicorn
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import PydanticObjectId
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._analysis import build, parse_steps
from beanie.platform.admin._browse import (
    coerce,
    condition_filter,
    find_field,
    parse_condition,
)
from beanie.platform.admin._models import ModelCatalog
from tests.support.database import init_on, server_dsn
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

_REAL_PLAYWRIGHT_CACHE = os.environ.get(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path.home() / ".cache" / "ms-playwright"),
)


class UxFixCustomer(Document):
    name: str
    tier: str
    joined_at: dt.datetime
    birth_date: dt.date

    class Settings:
        name = "customers"


class UxFixOrder(Document):
    customer_id: PydanticObjectId
    status: str
    total: float

    class Settings:
        name = "orders"
        use_soft_delete = True


MODELS: tuple[type[Document], ...] = (UxFixCustomer, UxFixOrder)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


# ------------------------------------------- Fix 2: date/datetime coercion


def test_date_and_datetime_coercion_accepts_year_year_month_and_iso() -> None:
    registry = ModelCatalog.build(MODELS)
    root = registry.views["customers"].schema.root
    joined_at = find_field(root, "joined_at")
    birth_date = find_field(root, "birth_date")

    assert coerce("2025", joined_at) == dt.datetime(2025, 1, 1, tzinfo=dt.UTC)
    assert coerce("2025-03", joined_at) == dt.datetime(
        2025, 3, 1, tzinfo=dt.UTC
    )
    assert coerce("2025-03-15", joined_at) == dt.datetime(
        2025, 3, 15, tzinfo=dt.UTC
    )
    assert coerce("2025-03-15T10:30:00Z", joined_at) == dt.datetime(
        2025, 3, 15, 10, 30, tzinfo=dt.UTC
    )
    assert coerce("2025", birth_date) == dt.datetime(2025, 1, 1, tzinfo=dt.UTC)
    assert condition_filter(parse_condition("joined_at|gte|2025"), root) == {
        "joined_at": {"$gte": dt.datetime(2025, 1, 1, tzinfo=dt.UTC)}
    }


def test_analysis_build_generates_datetime_python_and_bson_date(
    admin_models: tuple[type[Document], ...],
) -> None:
    registry = ModelCatalog.build(admin_models)
    view = registry.views["customers"]
    roots = {"customers": view.schema.root}
    steps = parse_steps(["filter|joined_at|gte|2025"])
    built = build(view, steps, roots, registry.views)

    assert built.pipeline == [
        {
            "$match": {
                "joined_at": {"$gte": dt.datetime(2025, 1, 1, tzinfo=dt.UTC)}
            }
        }
    ]
    assert "from datetime import datetime, timezone" in built.python
    assert (
        "UxFixCustomer.joined_at >= datetime(2025, 1, 1, tzinfo=timezone.utc)"
        in built.python
    )


# --------------------------------- Fix 1 & 2 & 3: HTTP route & HTML behavior


async def test_analysis_step_editing_in_place_preserves_order(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    base_steps = [
        ("s", "filter|tier|is|gold"),
        ("s", "sort|name|asc"),
        ("s", "limit|10"),
    ]
    page = await client.get("/c/customers/analysis", params=base_steps)
    assert page.status_code == 200
    html = page.text
    assert 'name="edit" value="0"' in html
    assert 'name="edit" value="1"' in html
    assert 'name="edit" value="2"' in html
    assert "data-step-cancel" in html
    assert "style=" not in html

    # Edit step 0 (filter) in place: order of steps 1 and 2 must remain intact
    edited = await client.get(
        "/c/customers/analysis",
        params=[
            *base_steps,
            ("edit", "0"),
            ("kind", "filter"),
            ("a1", "tier"),
            ("a2", "is"),
            ("a3", "silver"),
        ],
        follow_redirects=False,
    )
    assert edited.status_code == 303
    location = edited.headers["location"]
    parsed_steps = parse_qs(urlparse(location).query).get("s", [])
    assert parsed_steps == [
        "filter|tier|is|silver",
        "sort|name|asc",
        "limit|10",
    ]

    # Edit step 1 (sort) in place
    edited_sort = await client.get(
        "/c/customers/analysis",
        params=[
            *base_steps,
            ("edit", "1"),
            ("kind", "sort"),
            ("a1", "joined_at"),
            ("a2", "desc"),
        ],
        follow_redirects=False,
    )
    assert edited_sort.status_code == 303
    assert parse_qs(urlparse(edited_sort.headers["location"]).query).get(
        "s"
    ) == [
        "filter|tier|is|gold",
        "sort|joined_at|desc",
        "limit|10",
    ]

    # Edit step 2 (limit) in place
    edited_limit = await client.get(
        "/c/customers/analysis",
        params=[
            *base_steps,
            ("edit", "2"),
            ("kind", "limit"),
            ("a1", "25"),
        ],
        follow_redirects=False,
    )
    assert edited_limit.status_code == 303
    assert parse_qs(urlparse(edited_limit.headers["location"]).query).get(
        "s"
    ) == [
        "filter|tier|is|gold",
        "sort|name|asc",
        "limit|25",
    ]


async def test_browse_and_analysis_filter_datetime_by_year_and_no_deleted_warning(
    make_client: Callable[..., Any],
) -> None:
    old = UxFixCustomer(
        name="Ada 2024",
        tier="gold",
        joined_at=dt.datetime(2024, 6, 15, tzinfo=dt.UTC),
        birth_date=dt.date(1990, 5, 1),
    )
    recent = UxFixCustomer(
        name="Grace 2025",
        tier="gold",
        joined_at=dt.datetime(2025, 8, 20, tzinfo=dt.UTC),
        birth_date=dt.date(1992, 7, 2),
    )
    await old.insert()
    await recent.insert()
    assert recent.id is not None
    await UxFixOrder(
        customer_id=recent.id, status="paid", total=120.0
    ).insert()

    client = await make_client()

    # Browse filter with year-only `2025`
    browse_resp = await client.get(
        "/c/customers", params=[("f", "joined_at|gte|2025")]
    )
    assert browse_resp.status_code == 200
    assert "Grace 2025" in browse_resp.text
    assert "Ada 2024" not in browse_resp.text

    # Analysis filter with year-only `2025`
    an_resp = await client.get(
        "/c/customers/analysis", params=[("s", "filter|joined_at|gte|2025")]
    )
    assert an_resp.status_code == 200
    assert "Grace 2025" in an_resp.text
    assert "Ada 2024" not in an_resp.text
    assert "data-date-fields=" in an_resp.text
    assert "field '_deleted_at'" not in an_resp.text
    assert "not in the known schema" not in an_resp.text
    an_py = await client.get(
        "/c/customers/analysis",
        params=[("s", "filter|joined_at|gte|2025"), ("view", "python")],
    )
    assert an_py.status_code == 200
    plain_text = re.sub(r"<[^>]+>", "", an_py.text)
    assert "datetime(2025, 1, 1, tzinfo=timezone.utc)" in plain_text

    # Analysis joining non-soft-delete Customer with soft-delete Order:
    # must NOT emit spurious `_deleted_at is not in the known schema` warning!
    join_resp = await client.get(
        "/c/customers/analysis",
        params=[("s", "join|orders|_id|customer_id|inner")],
    )
    assert join_resp.status_code == 200
    assert "Grace 2025" in join_resp.text
    assert "field '_deleted_at'" not in join_resp.text
    assert "not in the known schema" not in join_resp.text


# ---------------------------------------------- real Chromium Playwright E2E


async def test_analysis_edit_date_and_no_deleted_warning_in_real_chromium(
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[type[Document], ...],
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _REAL_PLAYWRIGHT_CACHE)
    old = UxFixCustomer(
        name="Ada 2024",
        tier="silver",
        joined_at=dt.datetime(2024, 6, 15, tzinfo=dt.UTC),
        birth_date=dt.date(1990, 5, 1),
    )
    recent = UxFixCustomer(
        name="Grace 2025",
        tier="gold",
        joined_at=dt.datetime(2025, 8, 20, tzinfo=dt.UTC),
        birth_date=dt.date(1992, 7, 2),
    )
    await old.insert()
    await recent.insert()
    assert recent.id is not None
    await UxFixOrder(
        customer_id=recent.id, status="paid", total=120.0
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

            await page.goto(f"{base_url}/c/customers/analysis?key={key}")
            await page.wait_for_load_state("networkidle")

            # 1. Add Filter on datetime field `joined_at >= 2025`
            await page.locator("details.step-add > summary").click()
            filter_box = page.locator(
                "details.step-add details.step-kind", has_text="Filter"
            )
            await filter_box.locator("> summary").click()
            await filter_box.locator('input[name="a1"]').click()
            await filter_box.locator(
                ".combo-option", has_text="joined_at"
            ).first.click()

            # Date placeholder hint and date picker appear for datetime field
            val_input = filter_box.locator('input[name="a3"]')
            placeholder = await val_input.get_attribute("placeholder") or ""
            assert "YYYY-MM-DD" in placeholder
            assert await filter_box.locator("input.date-pick").is_visible()

            await filter_box.locator('select[name="a2"]').select_option("gte")
            await val_input.fill("2025")
            await filter_box.locator('button[type="submit"]').click()
            await page.wait_for_url(re.compile(r"joined_at"))
            await page.wait_for_load_state("networkidle")

            table_text = await page.locator(".an-table").inner_text()
            assert "Grace 2025" in table_text
            assert "Ada 2024" not in table_text
            await page.locator('.an-tabs a:has-text("Python")').click()
            await page.wait_for_load_state("networkidle")
            python_text = await page.locator("#analysis-python").inner_text()
            assert "datetime(2025, 1, 1, tzinfo=timezone.utc)" in python_text
            await page.locator('.an-tabs a:has-text("Result")').click()
            await page.wait_for_load_state("networkidle")
            page_body = await page.locator("body").inner_text()
            assert "not in the known schema" not in page_body
            assert "_deleted_at" not in page_body

            # 2. Add a Limit step so we can verify in-place editing preserves order
            await page.locator("details.step-add > summary").click()
            limit_box = page.locator(
                "details.step-add details.step-kind", has_text="Limit"
            )
            await limit_box.locator("> summary").click()
            await limit_box.locator('input[name="a1"]').fill("5")
            await limit_box.locator('button[type="submit"]').click()
            await page.wait_for_url(re.compile(r"limit"))
            await page.wait_for_load_state("networkidle")

            # 3. Edit Step 0 (Filter) in place: change `2025` -> `2024`
            step0 = page.locator('.step-card[data-step-index="0"]')
            await step0.locator("summary.step-edit").click()
            edit_val = step0.locator('input[name="a3"]')
            assert await edit_val.input_value() == "2025"
            await edit_val.fill("2024")
            await step0.locator(
                'button[type="submit"]', has_text="Save"
            ).click()
            await page.wait_for_url(re.compile(r"2024"))
            await page.wait_for_load_state("networkidle")

            # Step 0 updated in place, Step 1 is still Limit 5
            cards = await page.locator(
                ".step-card[data-step-index]"
            ).all_text_contents()
            assert len(cards) == 2
            assert "joined_at >= 2024" in cards[0]
            assert "5 rows" in cards[1]
            table_after = await page.locator(".an-table").inner_text()
            assert "Ada 2024" in table_after
            assert "Grace 2025" in table_after

            # 4. Join soft-delete `orders` collection -> zero `_deleted_at` warning
            await page.locator("details.step-add > summary").click()
            join_box = page.locator(
                "details.step-add details.step-kind", has_text="Join"
            )
            await join_box.locator("> summary").click()
            await join_box.locator('select[name="a1"]').select_option("orders")
            await join_box.locator('input[name="a2"]').fill("_id")
            await join_box.locator('input[name="a3"]').click()
            await join_box.locator(
                '[data-combo-role="join-there"] .combo-option',
                has_text="customer_id",
            ).first.click()
            await join_box.locator('button[type="submit"]').click()
            await page.wait_for_url(re.compile(r"join"))
            await page.wait_for_load_state("networkidle")

            body_after_join = await page.locator("body").inner_text()
            assert "not in the known schema" not in body_after_join
            assert "field '_deleted_at'" not in body_after_join

            await browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=3)

    assert console_errors == []
    assert page_errors == []


async def test_analysis_step_cards_use_pencil_icon_not_edit_or_change_text(
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[type[Document], ...],
) -> None:
    from beanie._modes import Mode, RunMode
    from tests.support.admin import KEY, open_admin_client

    cfg = AdminConfig(run=RunMode.LOCAL, key=KEY, mode=Mode.FULL)
    async with open_admin_client(
        scratch_db, cfg, models=admin_models
    ) as client:
        resp = await client.get(
            "/c/customers/analysis",
            params={"s": "filter|tier|is|gold"},
        )
        assert resp.status_code == 200
        html = resp.text
        steps_html = html.split('<div class="an-steps">')[1].split(
            '<div class="an-result">'
        )[0]
        assert ">Edit<" not in steps_html
        assert ">Change<" not in steps_html
        assert '<svg class="icon"' in steps_html
        assert 'aria-label="Edit show as"' in steps_html
        assert steps_html.index(
            '<details class="step-add">'
        ) < steps_html.index("step-card-show")
        assert "style=" not in html
