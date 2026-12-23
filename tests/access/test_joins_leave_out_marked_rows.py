"""Soft-delete filtering across joins and `explain`.

Joins (`$lookup`, `$unionWith`, `$graphLookup`, and `$facet`) into a
soft-delete collection exclude marked rows unless `with_deleted=True`, and
`explain` plans the filtered pipeline.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._results import Page
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Item(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "items"
        use_soft_delete = True


class Order(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


# ----------------------------------------------------------------- joins


@pytest.fixture
async def shop_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_inspect_shop") as db:
        await init_on(db, Item, Order)
        await db["orders"].insert_many(
            [{"_id": 1, "item": "i1"}, {"_id": 2, "item": "i2"}]
        )
        await db["items"].insert_many(
            [
                {"_id": "i1", "label": "live", "parent": None},
                {
                    "_id": "i2",
                    "label": "gone",
                    "parent": "i1",
                    "_deleted_at": "2026-01-01",
                },
            ]
        )
        yield db


def _service_of(db: AsyncDatabase[Any]) -> DataService:
    return DataService(
        db,
        Policy(mode=Mode.READ_ONLY),
        models={"items": Item, "orders": Order},
    )


def _labels(page: Page, key: str = "joined") -> list[str]:
    found: list[str] = []
    for document in page.documents:
        for item in document.get(key, []):
            found.append(item["label"])
    return sorted(found)


async def test_plain_lookup_leaves_out_marked_rows(
    shop_db: AsyncDatabase[Any],
) -> None:
    page = await _service_of(shop_db).aggregate(
        "orders",
        [
            {
                "$lookup": {
                    "from": "items",
                    "localField": "item",
                    "foreignField": "_id",
                    "as": "joined",
                }
            }
        ],
    )
    assert _labels(page) == ["live"]
    assert not any("rows marked as deleted" in note for note in page.notes)


async def test_pipeline_lookup_leaves_out_marked_rows(
    shop_db: AsyncDatabase[Any],
) -> None:
    page = await _service_of(shop_db).aggregate(
        "orders",
        [
            {
                "$lookup": {
                    "from": "items",
                    "let": {"i": "$item"},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$i"]}}}
                    ],
                    "as": "joined",
                }
            }
        ],
    )
    assert _labels(page) == ["live"]


async def test_union_leaves_out_marked_rows(
    shop_db: AsyncDatabase[Any],
) -> None:
    page = await _service_of(shop_db).aggregate(
        "orders",
        [{"$unionWith": "items"}, {"$match": {"label": {"$exists": True}}}],
    )
    assert sorted(d["label"] for d in page.documents) == ["live"]
    page = await _service_of(shop_db).aggregate(
        "orders",
        [
            {"$unionWith": {"coll": "items", "pipeline": []}},
            {"$match": {"label": {"$exists": True}}},
        ],
    )
    assert sorted(d["label"] for d in page.documents) == ["live"]


async def test_graph_lookup_leaves_out_marked_rows(
    shop_db: AsyncDatabase[Any],
) -> None:
    await shop_db["items"].insert_one(
        {"_id": "i3", "label": "child", "parent": "i1"}
    )
    stage = {
        "$graphLookup": {
            "from": "items",
            "startWith": "$item",
            "connectFromField": "_id",
            "connectToField": "parent",
            "as": "joined",
        }
    }
    page = await _service_of(shop_db).aggregate("orders", [stage])
    assert _labels(page) == ["child"]
    with_deleted = await _service_of(shop_db).aggregate(
        "orders", [stage], with_deleted=True
    )
    assert _labels(with_deleted) == ["child", "gone"]


async def test_lookup_inside_facet_is_filtered_too(
    shop_db: AsyncDatabase[Any],
) -> None:
    page = await _service_of(shop_db).aggregate(
        "orders",
        [
            {
                "$facet": {
                    "x": [
                        {
                            "$lookup": {
                                "from": "items",
                                "localField": "item",
                                "foreignField": "_id",
                                "as": "joined",
                            }
                        }
                    ]
                }
            }
        ],
    )
    found = [
        item["label"]
        for row in page.documents[0]["x"]
        for item in row["joined"]
    ]
    assert found == ["live"]


async def test_with_deleted_keeps_marked_rows_in_join(
    shop_db: AsyncDatabase[Any],
) -> None:
    page = await _service_of(shop_db).aggregate(
        "orders",
        [
            {
                "$lookup": {
                    "from": "items",
                    "localField": "item",
                    "foreignField": "_id",
                    "as": "joined",
                }
            }
        ],
        with_deleted=True,
    )
    assert _labels(page) == ["gone", "live"]


async def test_explain_plans_the_filtered_pipeline(
    shop_db: AsyncDatabase[Any],
) -> None:
    explained = await _service_of(shop_db).explain("items", [{"$match": {}}])
    assert "_deleted_at" in str(explained.plan)
