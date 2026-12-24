"""Feature and Playwright E2E tests for nested sub-element & list-item inline editing (#1379)."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import pwd
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import pytest
import uvicorn
from bson import Decimal128
from pydantic import BaseModel, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.fields import Sensitive
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, AdminClient, with_edit_log_in_database
from tests.support.admin_flow import editable_fields
from tests.support.database import init_on
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


class GeoPoint(BaseModel):
    lat: float
    lng: float


class Destination(BaseModel):
    city: str = Field(min_length=2)
    apartment: str | None = None
    geo: GeoPoint


class ShippingInfo(BaseModel):
    carrier: Literal["UPS", "DHL", "FedEx"] = "UPS"
    expedited: bool = False
    shipped_at: dt.datetime | None = None
    secret_code: Sensitive[str] | None = None
    destination: Destination


class Fulfillment(BaseModel):
    warehouse: str
    aisle: str


class OrderLine(BaseModel):
    sku: str
    quantity: int = Field(ge=1)
    unit_price: Decimal = Decimal("10.00")
    fulfillment: Fulfillment


class ShipmentDoc(Document):
    code: str
    shipping: ShippingInfo
    lines: list[OrderLine]
    tags: list[str]

    class Settings:
        name = "nested_shipments"


MODELS: tuple[type[Document], ...] = (ShipmentDoc,)


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    return with_edit_log_in_database(make_client)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


async def _insert_shipment(db: AsyncDatabase[Any]) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "code": "SHP-100",
        "shipping": {
            "carrier": "UPS",
            "expedited": False,
            "shipped_at": dt.datetime(2026, 5, 10, 9, 15, 0, tzinfo=dt.UTC),
            "secret_code": "top-secret-99",
            "destination": {
                "city": "Rome",
                "apartment": None,
                "geo": {"lat": 41.9028, "lng": 12.4964},
            },
        },
        "lines": [
            {
                "sku": "KB-01",
                "quantity": 2,
                "unit_price": Decimal128("49.50"),
                "fulfillment": {"warehouse": "EU-1", "aisle": "B4"},
            },
            {
                "sku": "MS-02",
                "quantity": 5,
                "unit_price": Decimal128("19.99"),
                "fulfillment": {"warehouse": "EU-2", "aisle": "C1"},
            },
        ],
        "tags": ["urgent", "fragile"],
    }
    inserted = await db["nested_shipments"].insert_one(doc)
    found = await db["nested_shipments"].find_one(
        {"_id": inserted.inserted_id}
    )
    assert found is not None
    return found


async def _send_inline(
    client: AdminClient,
    doc_id: Any,
    fields: list[dict[str, Any]],
    *,
    view: str = "list",
) -> dict[str, Any]:
    reply = await client.post(
        "/c/nested_shipments/inline",
        json={
            "view": view,
            "documents": [{"id": str(doc_id), "fields": fields}],
        },
        headers=TOKEN,
    )
    assert reply.status_code == 200, reply.text
    result: dict[str, Any] = reply.json()["results"][0]
    return result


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


# ------------------------------------------------ 1. HTML metadata & rendering


async def test_list_json_and_detail_views_offer_nested_sub_element_pencils(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL), models=[ShipmentDoc]
    )
    row = await _insert_shipment(scratch_db)

    for path in (
        "/c/nested_shipments?view=list",
        "/c/nested_shipments?view=json",
        f"/c/nested_shipments/d/{row['_id']}",
    ):
        reply = await client.get(path)
        assert reply.status_code == 200, path
        offered = editable_fields(reply.text)

        # Outer JSON pencils preserved
        for outer in (
            "shipping",
            "shipping.destination",
            "shipping.destination.geo",
            "lines",
            "lines.0",
            "lines.0.fulfillment",
            "tags",
        ):
            assert outer in offered, (path, outer)
            assert offered[outer]["data-widget"] == "json", (path, outer)

        # Individual leaf sub-element pencils with typed widgets
        assert offered["shipping.carrier"]["data-widget"] == "text", path
        carrier_opts = offered["shipping.carrier"]["data-options"]
        assert carrier_opts is not None
        assert json.loads(carrier_opts) == [
            "UPS",
            "DHL",
            "FedEx",
        ]
        assert offered["shipping.expedited"]["data-widget"] == "bool", path
        assert offered["shipping.shipped_at"]["data-widget"] == "datetime", (
            path
        )
        assert "data-nullable" in offered["shipping.destination.apartment"]
        assert "data-null" in offered["shipping.destination.apartment"]
        assert offered["shipping.destination.city"]["data-old"] == "Rome", path
        assert (
            offered["shipping.destination.geo.lat"]["data-inputmode"]
            == "decimal"
        )
        assert offered["lines.0.quantity"]["data-inputmode"] == "numeric", path
        assert offered["lines.0.unit_price"]["data-inputmode"] == "decimal"
        assert offered["lines.0.fulfillment.aisle"]["data-old"] == "B4", path
        assert offered["tags.0"]["data-old"] == "urgent", path
        assert offered["tags.1"]["data-old"] == "fragile", path

        # Sensitive nested field is not editable inline
        assert "shipping.secret_code" not in offered, path


# ------------------------------------------------ 2. Backend dot-path patching


async def test_nested_dot_path_edit_updates_only_target_and_returns_ancestors(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL), models=[ShipmentDoc]
    )
    row = await _insert_shipment(scratch_db)

    result = await _send_inline(
        client,
        row["_id"],
        [
            {
                "name": "shipping.destination.geo.lat",
                "old": "41.9028",
                "old_null": False,
                "new": "48.8566",
                "null": False,
                "force": False,
            },
            {
                "name": "lines.0.quantity",
                "old": "2",
                "old_null": False,
                "new": "9",
                "null": False,
                "force": False,
            },
            {
                "name": "tags.0",
                "old": "urgent",
                "old_null": False,
                "new": "express",
                "null": False,
                "force": False,
            },
        ],
    )
    assert result["status"] == "saved", result
    assert result["values"]["shipping.destination.geo.lat"]["old"] == "48.8566"
    assert result["values"]["lines.0.quantity"]["old"] == "9"
    assert result["values"]["tags.0"]["old"] == "express"
    assert "shipping" in result.get("ancestors", {})
    assert "48.8566" in result["ancestors"]["shipping"]["old"]

    after = await scratch_db["nested_shipments"].find_one({"_id": row["_id"]})
    assert after is not None
    assert after["shipping"]["destination"]["geo"] == {
        "lat": 48.8566,
        "lng": 12.4964,
    }
    assert after["shipping"]["destination"]["city"] == "Rome"
    assert after["shipping"]["carrier"] == "UPS"
    assert after["lines"][0]["quantity"] == 9
    assert after["lines"][0]["sku"] == "KB-01"
    assert after["lines"][1]["quantity"] == 5
    assert after["tags"] == ["express", "fragile"]


async def test_nested_dot_path_validation_conflict_and_safety_refusals(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL), models=[ShipmentDoc]
    )
    row = await _insert_shipment(scratch_db)

    # Conflict on stale nested old value
    conflict = await _send_inline(
        client,
        row["_id"],
        [
            {
                "name": "shipping.destination.city",
                "old": "Milan",
                "old_null": False,
                "new": "Turin",
                "null": False,
                "force": False,
            }
        ],
    )
    assert conflict["status"] == "conflict", conflict
    assert conflict["conflicts"] == [
        {
            "name": "shipping.destination.city",
            "current": "Rome",
            "null": False,
        }
    ]

    # Pydantic constraint failure on nested path
    invalid = await _send_inline(
        client,
        row["_id"],
        [
            {
                "name": "lines.0.quantity",
                "old": "2",
                "old_null": False,
                "new": "0",
                "null": False,
                "force": False,
            }
        ],
    )
    assert invalid["status"] == "error", invalid
    assert any(
        fe["field"] == "lines.0.quantity"
        for fe in invalid.get("field_errors", [])
    ), invalid

    # Overlapping parent + child in one payload refused
    overlap = await _send_inline(
        client,
        row["_id"],
        [
            {
                "name": "tags",
                "old": json.dumps(["urgent", "fragile"], indent=2),
                "old_null": False,
                "new": '["a"]',
                "null": False,
                "force": False,
            },
            {
                "name": "tags.0",
                "old": "urgent",
                "old_null": False,
                "new": "b",
                "null": False,
                "force": False,
            },
        ],
    )
    assert overlap["status"] == "error", overlap

    # Sensitive nested path, _id sub-path, $ operator, out-of-range index refused
    for bad_path in (
        "shipping.secret_code",
        "_id.foo",
        "shipping.$set",
        "tags.99",
    ):
        bad = await _send_inline(
            client,
            row["_id"],
            [
                {
                    "name": bad_path,
                    "old": "x",
                    "old_null": False,
                    "new": "y",
                    "null": False,
                    "force": False,
                }
            ],
        )
        assert bad["status"] == "error", (bad_path, bad)


# ------------------------------------------------ 3. Real Playwright E2E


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


async def test_playwright_nested_sub_element_and_outer_json_inline_editing(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL), models=[ShipmentDoc]
    )
    row = await _insert_shipment(scratch_db)
    doc_id = str(row["_id"])
    executable = _chromium_executable()

    async_playwright = pytest.importorskip(
        "playwright.async_api"
    ).async_playwright
    async with (
        _live_server(client.app) as base_url,
        async_playwright() as pw,
    ):
        browser = await (
            pw.chromium.launch(executable_path=executable)
            if executable is not None
            else pw.chromium.launch()
        )
        context = await browser.new_context()
        page = await context.new_page()
        try:
            # Authenticate via local key cookie by visiting with ?key=
            await page.goto(
                f"{base_url}/c/nested_shipments?view=list&key={KEY}",
                wait_until="networkidle",
            )

            card = page.locator(f'article[data-doc][data-id="{doc_id}"]')
            await card.wait_for(state="visible")

            # 1. Expand 4-level nested object: shipping -> destination -> geo -> lat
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
            lat_pencil = lat_field.locator("> [data-inline-pencil]")
            await lat_pencil.wait_for(state="visible")
            await lat_pencil.click()
            lat_input = lat_field.locator(".inline-input")
            await lat_input.fill("48.8566")
            await lat_input.press("Enter")

            # 2. Parent/child conflict guard: dirty child blocks parent JSON edit
            await card.locator(
                'details[data-field="shipping"] > summary'
            ).hover()
            await card.locator(
                'details[data-field="shipping"] > summary > [data-inline-pencil]'
            ).click()
            assert (
                await card.locator(
                    'details[data-field="shipping"] > .inline-editor'
                ).count()
                == 0
            )
            say_text = await page.locator(
                "#inline-bar [data-inline-say]"
            ).inner_text()
            assert "shipping" in say_text
            # Dirty child edit was NOT dropped
            assert await lat_field.evaluate(
                "el => el.classList.contains('is-changed')"
            )

            # 3. Expand lines -> 0 -> quantity and edit it
            await card.locator('details[data-field="lines"] > summary').click()
            await card.locator(
                'details[data-field="lines.0"] > summary'
            ).click()
            qty_field = card.locator('[data-field="lines.0.quantity"]')
            await qty_field.hover()
            await qty_field.locator("> [data-inline-pencil]").click()
            qty_input = qty_field.locator(".inline-input")
            await qty_input.fill("7")
            await qty_input.press("Enter")

            # 4. Expand tags -> 0 and edit it
            await card.locator('details[data-field="tags"] > summary').click()
            tag0_field = card.locator('[data-field="tags.0"]')
            await tag0_field.hover()
            await tag0_field.locator("> [data-inline-pencil]").click()
            tag0_input = tag0_field.locator(".inline-input")
            await tag0_input.fill("priority")
            await tag0_input.press("Enter")

            # Save all three nested edits
            await page.locator("#inline-bar [data-inline-save-all]").click()
            await page.locator("#toast-stack [data-toast]").wait_for(
                state="visible"
            )

            # Reload and verify in MongoDB ONLY those sub-elements changed
            await page.reload(wait_until="networkidle")
            after = await scratch_db["nested_shipments"].find_one(
                {"_id": row["_id"]}
            )
            assert after is not None
            assert after["shipping"]["destination"]["geo"] == {
                "lat": 48.8566,
                "lng": 12.4964,
            }
            assert after["shipping"]["destination"]["city"] == "Rome"
            assert after["shipping"]["carrier"] == "UPS"
            assert after["lines"][0]["quantity"] == 7
            assert after["lines"][0]["sku"] == "KB-01"
            assert after["lines"][1]["quantity"] == 5
            assert after["tags"] == ["priority", "fragile"]

            # 5. Outer JSON pencil on tags edits the entire list as JSON
            card = page.locator(f'article[data-doc][data-id="{doc_id}"]')
            tags_nest = card.locator('details[data-field="tags"]')
            await tags_nest.locator("> summary").hover()
            await tags_nest.locator("> summary > [data-inline-pencil]").click()
            tags_area = tags_nest.locator("textarea.inline-input")
            await tags_area.wait_for(state="visible")
            await tags_area.fill('["alpha", "beta", "gamma"]')
            await tags_area.press("Control+Enter")
            await page.locator("#inline-bar [data-inline-save-all]").click()
            await page.locator("#toast-stack [data-toast]").wait_for(
                state="visible"
            )
            await page.reload(wait_until="networkidle")
            after_tags = await scratch_db["nested_shipments"].find_one(
                {"_id": row["_id"]}
            )
            assert after_tags is not None
            assert after_tags["tags"] == ["alpha", "beta", "gamma"]

            # 6. Document Detail page: edit 4-level nested lines.0.fulfillment.aisle
            await page.goto(
                f"{base_url}/c/nested_shipments/d/{doc_id}",
                wait_until="networkidle",
            )
            aisle_row = page.locator(
                '.doc-row[data-field="lines.0.fulfillment.aisle"]'
            )
            await aisle_row.wait_for(state="visible")
            await aisle_row.hover()
            aisle_pencil = aisle_row.locator("> [data-inline-pencil]")
            await aisle_pencil.wait_for(state="visible")
            await aisle_pencil.click()
            aisle_input = aisle_row.locator(".inline-input")
            await aisle_input.fill("Z9")
            await aisle_input.press("Enter")
            await page.locator("#inline-bar [data-inline-save-all]").click()
            await page.locator("#toast-stack [data-toast]").wait_for(
                state="visible"
            )
            await page.reload(wait_until="networkidle")
            after_detail = await scratch_db["nested_shipments"].find_one(
                {"_id": row["_id"]}
            )
            assert after_detail is not None
            assert after_detail["lines"][0]["fulfillment"] == {
                "warehouse": "EU-1",
                "aisle": "Z9",
            }
            assert after_detail["lines"][1]["fulfillment"] == {
                "warehouse": "EU-2",
                "aisle": "C1",
            }
        finally:
            await browser.close()
