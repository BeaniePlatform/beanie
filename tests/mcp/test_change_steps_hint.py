"""Characterization: the hint of an unknown change step lists every step of its way that a full box offers."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Order(Document):
    number: int

    class Settings:
        name = "orders"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_change_hint") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_many([{"number": i} for i in range(3)])
        yield db


async def test_the_hint_of_a_full_box_lists_every_step_of_the_way(
    shop: AsyncDatabase[Any],
) -> None:
    box = Toolbox(
        DataService(shop, Policy(mode=Mode.FULL), models={"orders": Order})
    )
    answer = await box.call(
        "change", {"way": "query", "step": "remove", "collection": "orders"}
    )
    assert answer == {
        "ok": False,
        "error": "unknown step 'remove' for the way 'query'; did you mean "
        "'restore'?",
        "hint": "Steps of the way 'query': update, delete, restore",
    }


async def test_write_pipeline_is_an_unknown_step(
    shop: AsyncDatabase[Any],
) -> None:
    box = Toolbox(
        DataService(shop, Policy(mode=Mode.FULL), models={"orders": Order})
    )
    answer = await box.call(
        "change",
        {"way": "query", "step": "write_pipeline", "collection": "orders"},
    )
    assert answer == {
        "ok": False,
        "error": "unknown step 'write_pipeline' for the way 'query'",
        "hint": "Steps of the way 'query': update, delete, restore",
    }


async def test_a_pipeline_argument_is_refused_and_nothing_is_written(
    shop: AsyncDatabase[Any],
) -> None:
    box = Toolbox(
        DataService(shop, Policy(mode=Mode.FULL), models={"orders": Order})
    )
    answer = await box.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "orders",
            "pipeline": [{"$match": {}}, {"$out": "copy"}],
        },
    )
    assert answer["ok"] is False
    assert answer["error"] == "the tool 'change' has no argument 'pipeline'"
    assert answer["hint"]
    assert "copy" not in await shop.list_collection_names()
