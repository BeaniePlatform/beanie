"""Feature tests: the journal entry of an update or a change names the fields
that changed (never a value), whichever door the write came through."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Order(Document):
    number: int = 0
    state: str = ""
    note: str | None = None

    class Settings:
        name = "orders"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_journal_changes") as db:
        await init_on(db, Order)
        await db["orders"].insert_many(
            [{"number": 1, "state": "new", "note": "old"}, {"number": 2}]
        )
        yield db


def _box(db: AsyncDatabase[Any]) -> Toolbox:
    service = DataService(
        db,
        Policy(mode=Mode.NO_DELETE),
        models={"orders": Order},
        journal=Journal(db),
    )
    return Toolbox(service)


async def _entry(db: AsyncDatabase[Any]) -> dict[str, Any]:
    rows = [
        r
        async for r in db[journal_collection(SERVICE_COLLECTION)].find(
            {"security": False}
        )
    ]
    assert len(rows) == 1
    return rows[0]


async def test_an_update_by_query_names_the_fields_it_set_and_removed(
    shop: AsyncDatabase[Any],
) -> None:
    answer = await _box(shop).call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"number": 1},
            "update": {
                "$set": {"state": "paid"},
                "$unset": {"note": ""},
                "$inc": {"number": 5},
            },
        },
    )
    assert answer["ok"] is True, answer
    detail = (await _entry(shop))["detail"]
    assert set(detail["changes"]) == {"state", "note", "number"}
    assert detail["removed"] == ["note"]
    assert "paid" not in repr(detail)


async def test_a_change_by_object_names_the_fields_it_assigned(
    shop: AsyncDatabase[Any],
) -> None:
    answer = await _box(shop).call(
        "change",
        {
            "way": "object",
            "step": "change",
            "collection": "orders",
            "filter": {"number": 1},
            "set": {"state": "paid"},
        },
    )
    assert answer["ok"] is True, answer
    detail = (await _entry(shop))["detail"]
    assert set(detail["changes"]) == {"state"}
    assert detail["removed"] == []


async def test_a_rename_names_both_fields(shop: AsyncDatabase[Any]) -> None:
    answer = await _box(shop).call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"number": 1},
            "update": {"$rename": {"note": "memo"}},
        },
    )
    assert answer["ok"] is True, answer
    detail = (await _entry(shop))["detail"]
    assert set(detail["changes"]) == {"note", "memo"}


async def test_the_names_kept_in_an_entry_are_bounded(
    shop: AsyncDatabase[Any],
) -> None:
    answer = await _box(shop).call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"number": 1},
            "update": {"$set": {f"f{i}": i for i in range(300)}},
        },
    )
    assert answer["ok"] is True, answer
    detail = (await _entry(shop))["detail"]
    assert len(detail["changes"]) == 100
