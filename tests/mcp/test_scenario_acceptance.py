"""Acceptance query scenarios: real questions asked through the MCP `query` tool on a small shop."""

import datetime as dt
from collections.abc import AsyncIterator
from typing import Any

import pytest

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.scenario

DAY = dt.datetime(2024, 3, 1)


class Customer(Document):
    id: int
    name: str
    plan: str
    email: str

    class Settings:
        name = "customers"


class Order(Document):
    customer: int
    amount: int
    at: dt.datetime

    class Settings:
        name = "orders"


@pytest.fixture
async def shop_box() -> AsyncIterator[Toolbox]:
    async with scratch_database("mcp_acceptance") as db:
        await init_on(db, Customer, Order, skip_indexes=True)
        await db["customers"].insert_many(
            [
                {"_id": 1, "name": "ann", "plan": "pro", "email": "ann@x.io"},
                {"_id": 2, "name": "bob", "plan": "free", "email": "bob@x.io"},
                {"_id": 3, "name": "cy", "plan": "pro", "email": "cy@x.io"},
                {"_id": 4, "name": "dee", "plan": "free", "email": "dee@x.io"},
                {
                    "_id": 5,
                    "name": "bob again",
                    "plan": "free",
                    "email": "bob@x.io",
                },
            ]
        )
        orders = [
            (1, 120, 0),
            (1, 80, 1),
            (2, 15, 1),
            (3, 300, 2),
            (3, 45, 2),
            (2, 55, 3),
        ]
        await db["orders"].insert_many(
            [
                {
                    "customer": customer,
                    "amount": amount,
                    "at": DAY + dt.timedelta(days=day),
                }
                for customer, amount, day in orders
            ]
        )
        yield Toolbox(
            DataService(
                db,
                Policy(mode=Mode.READ_ONLY),
                models={"customers": Customer, "orders": Order},
            )
        )


async def _ask(
    box: Toolbox, collection: str, pipeline: list[dict[str, Any]]
) -> dict[str, Any]:
    answer = await box.call(
        "query", {"collection": collection, "pipeline": pipeline}
    )
    assert answer["ok"] is True, answer
    return answer


async def test_top_customers_with_their_plan(shop_box: Toolbox) -> None:
    answer = await _ask(
        shop_box,
        "orders",
        [
            {"$group": {"_id": "$customer", "revenue": {"$sum": "$amount"}}},
            {
                "$lookup": {
                    "from": "customers",
                    "localField": "_id",
                    "foreignField": "_id",
                    "as": "who",
                }
            },
            {"$unwind": "$who"},
            {
                "$project": {
                    "_id": 0,
                    "who.name": 1,
                    "who.plan": 1,
                    "revenue": 1,
                }
            },
            {"$sort": {"revenue": -1}},
            {"$limit": 2},
        ],
    )
    assert [
        (doc["who"]["name"], doc["who"]["plan"], doc["revenue"])
        for doc in answer["documents"]
    ] == [
        ("cy", "pro", 345),
        ("ann", "pro", 200),
    ]
    assert answer["exact"] is True


async def test_customers_who_never_ordered(shop_box: Toolbox) -> None:
    answer = await _ask(
        shop_box,
        "customers",
        [
            {
                "$lookup": {
                    "from": "orders",
                    "localField": "_id",
                    "foreignField": "customer",
                    "as": "orders",
                }
            },
            {"$match": {"orders": []}},
            {"$project": {"_id": 0, "name": 1}},
            {"$sort": {"name": 1}},
        ],
    )
    assert [doc["name"] for doc in answer["documents"]] == ["bob again", "dee"]


async def test_order_sizes_over_price_ranges(shop_box: Toolbox) -> None:
    answer = await _ask(
        shop_box,
        "orders",
        [
            {
                "$bucket": {
                    "groupBy": "$amount",
                    "boundaries": [0, 50, 100, 1000],
                    "output": {"orders": {"$sum": 1}},
                }
            }
        ],
    )
    spread = {doc["_id"]: doc["orders"] for doc in answer["documents"]}
    assert spread == {0: 2, 50: 2, 100: 2}


async def test_running_total_of_revenue_per_day(shop_box: Toolbox) -> None:
    answer = await _ask(
        shop_box,
        "orders",
        [
            {
                "$group": {
                    "_id": {"$dateTrunc": {"date": "$at", "unit": "day"}},
                    "revenue": {"$sum": "$amount"},
                }
            },
            {
                "$setWindowFields": {
                    "sortBy": {"_id": 1},
                    "output": {
                        "running": {
                            "$sum": "$revenue",
                            "window": {"documents": ["unbounded", "current"]},
                        }
                    },
                }
            },
            {"$sort": {"_id": 1}},
            {"$project": {"_id": 0, "revenue": 1, "running": 1}},
        ],
    )
    assert [
        (doc["revenue"], doc["running"]) for doc in answer["documents"]
    ] == [
        (120, 120),
        (95, 215),
        (345, 560),
        (55, 615),
    ]


async def test_saved_question_is_asked_again_and_shows_pipeline(
    shop_box: Toolbox,
) -> None:
    pipeline = [
        {"$group": {"_id": "$customer", "revenue": {"$sum": "$amount"}}},
        {"$match": {"revenue": {"$gte": 100}}},
        {"$sort": {"revenue": -1}},
    ]
    saved = await shop_box.call(
        "saved",
        {
            "action": "save",
            "name": "big_customers",
            "collection": "orders",
            "pipeline": pipeline,
        },
    )
    assert saved["ok"] is True
    answer = await shop_box.call("query", {"saved": "big_customers"})
    assert answer["ok"] is True
    assert [(doc["_id"], doc["revenue"]) for doc in answer["documents"]] == [
        (3, 345),
        (1, 200),
    ]
    assert answer["query"]["pipeline"] == pipeline


async def test_customers_entered_twice(shop_box: Toolbox) -> None:
    answer = await _ask(
        shop_box,
        "customers",
        [
            {
                "$group": {
                    "_id": "$email",
                    "entries": {"$sum": 1},
                    "names": {"$push": "$name"},
                }
            },
            {"$match": {"entries": {"$gt": 1}}},
        ],
    )
    [duplicate] = answer["documents"]
    assert duplicate["_id"] == "bob@x.io"
    assert duplicate["entries"] == 2
    assert sorted(duplicate["names"]) == ["bob", "bob again"]
