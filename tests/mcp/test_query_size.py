"""Feature tests: a query has one size limit, for a tool call as for the panel."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import MalformedQueryError
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.explore._spec import MAX_QUERY_CHARS, require_query_size
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Order(Document):
    number: int

    class Settings:
        name = "orders"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_query_size") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_one({"number": 1})
        yield db


def _big() -> dict[str, Any]:
    return {
        "collection": "orders",
        "pipeline": [{"$match": {"pad": "x" * MAX_QUERY_CHARS}}],
    }


async def test_a_query_over_the_limit_is_refused(
    shop: AsyncDatabase[Any],
) -> None:
    box = Toolbox(
        DataService(
            shop, Policy(mode=Mode.READ_ONLY), models={"orders": Order}
        )
    )
    answer = await box.call("query", _big())
    assert answer["ok"] is False
    assert "too long" in answer["error"]
    assert str(MAX_QUERY_CHARS) in answer["error"] + answer["hint"]


async def test_a_query_over_the_limit_is_not_saved(
    shop: AsyncDatabase[Any],
) -> None:
    box = Toolbox(
        DataService(
            shop, Policy(mode=Mode.READ_ONLY), models={"orders": Order}
        )
    )
    answer = await box.call(
        "saved", {"action": "save", "name": "big", **_big()}
    )
    assert answer["ok"] is False
    assert "too long" in answer["error"]


def test_a_query_of_exactly_the_limit_is_taken() -> None:
    require_query_size("x" * MAX_QUERY_CHARS)
    with pytest.raises(MalformedQueryError):
        require_query_size("x" * (MAX_QUERY_CHARS + 1))


def test_a_query_with_a_key_that_is_not_text_is_a_malformed_query() -> None:
    with pytest.raises(MalformedQueryError) as refused:
        require_query_size({(1, 2): "a", "b": 2})
    assert refused.value.beanie_hint
