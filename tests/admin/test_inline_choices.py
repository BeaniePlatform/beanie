"""The values a field may take are offered as choices by its inline editor."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from typing import Any, Literal

import pytest
from bson import Decimal128, ObjectId
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.admin._security import csrf_token
from tests.support.admin import (
    KEY,
    AdminClient,
)
from tests.support.admin_flow import editable_fields
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class OrdersRow(Document):
    status: Literal["paid", "shipped", "refunded"]
    total: Decimal128
    created_at: dt.datetime | None = None
    password: str = ""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    class Settings:
        name = "orders"


class TicketsRow(Document):
    num: int
    state: Literal["closed", "open"]
    queue: str
    title: str

    class Settings:
        name = "tickets"


MODELS: tuple[type[Document], ...] = (
    OrdersRow,
    TicketsRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
ORDER_ID = ObjectId("6554a1f0c3b2d4e5f6a7b8c9")


def _options_of(page: str, name: str) -> list[str] | None:
    field = editable_fields(page).get(name)
    assert field is not None, f"{name} has no pencil on the page"
    found = field.get("data-options")
    return json.loads(found) if found else None


@pytest.fixture
async def tickets(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await scratch_db["tickets"].insert_many(
        [
            {
                "num": i,
                "state": "open" if i % 2 else "closed",
                "queue": "support",
                "title": f"ticket {i}",
            }
            for i in range(60)
        ]
    )
    return scratch_db


async def _ticket_page(
    client: AdminClient, db: AsyncDatabase[Any], num: int = 1
) -> str:
    doc = await db["tickets"].find_one({"num": num})
    assert doc is not None
    return (await client.get(f"/c/tickets/d/{doc['_id']}")).text


@pytest.fixture
async def shop(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await scratch_db["orders"].insert_one(
        {
            "_id": ORDER_ID,
            "status": "paid",
            "total": Decimal128("214.00"),
            "created_at": dt.datetime(2026, 11, 13, tzinfo=dt.UTC),
            "password": "secret",
        }
    )
    return await make_client()


async def test_the_values_a_field_has_held_are_the_choices(
    make_client: Callable[..., Any], tickets: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    page = await _ticket_page(client, tickets)
    assert _options_of(page, "state") == ["closed", "open"]


async def test_a_field_that_held_one_value_is_plain_text(
    make_client: Callable[..., Any], tickets: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    page = await _ticket_page(client, tickets)
    assert _options_of(page, "queue") is None


async def test_free_text_is_never_a_choice(
    make_client: Callable[..., Any], tickets: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    page = await _ticket_page(client, tickets)
    assert _options_of(page, "title") is None


async def test_a_value_held_that_is_not_a_choice_is_added_to_the_list(
    make_client: Callable[..., Any], tickets: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await tickets["tickets"].update_one(
        {"num": 1}, {"$set": {"state": "reopened"}}
    )
    page = await _ticket_page(client, tickets)
    assert _options_of(page, "state") == ["closed", "open", "reopened"]


async def test_the_values_a_model_allows_are_the_choices_and_a_number_is_typed(
    shop: AdminClient,
) -> None:
    page = (await shop.get(f"/c/orders/d/{ORDER_ID}")).text
    assert sorted(_options_of(page, "status") or []) == [
        "paid",
        "refunded",
        "shipped",
    ]
    assert editable_fields(page)["total"]["data-widget"] == "text"
