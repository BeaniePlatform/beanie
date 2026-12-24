"""Feature tests for built-in MCP recipe Frame text: no raw_stage, read_code compatibility, and database parity."""

import datetime as dt
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import MalformedQueryError, RecipeError
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.explore._code import read_code
from beanie.platform.explore._recipes import (
    Param,
    Recipe,
    RecipeBook,
    builtin_recipes,
)
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import (
    init_on,
    require_server_version,
    scratch_database,
)

pytestmark = pytest.mark.feature

BOOK = builtin_recipes()
NAMES = BOOK.names()


class Order(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_recipes") as db:
        await init_on(db, Order, skip_indexes=True)
        base = dt.datetime(2026, 1, 1)
        await db["orders"].insert_many(
            [
                {
                    "status": ["paid", "new", "void"][i % 3],
                    "created_at": base + dt.timedelta(days=i * 7),
                    "email": None if i % 5 == 0 else f"u{i % 11}@x.io",
                    "amount": float((i * 37) % 101),
                    "customer_id": i % 9,
                }
                for i in range(60)
            ]
        )
        await db["orders"].insert_many(
            [
                {"status": "paid"},
                {"status": "new", "amount": "text", "email": None},
            ]
        )
        yield db


def _arguments(name: str) -> dict[str, Any]:
    return {**BOOK.get(name).example, "collection": "orders"}


async def _rows(
    db: AsyncDatabase[Any], pipeline: Sequence[Mapping[str, Any]]
) -> list[Any]:
    cursor = await db["orders"].aggregate(pipeline)
    raw = await cursor.to_list()
    loaded: list[Any] = json.loads(json.dumps(raw, default=str))
    return loaded


def _canonical(rows: Sequence[Any]) -> list[str]:
    return sorted(json.dumps(row, sort_keys=True) for row in rows)


@pytest.mark.parametrize("name", NAMES)
def test_the_text_of_a_recipe_has_no_raw_stage(name: str) -> None:
    text = BOOK.python(name, _arguments(name))
    assert "raw_stage" not in text
    assert text.lstrip("(\n ").startswith('frame("orders")')


@pytest.mark.parametrize("name", NAMES)
def test_read_code_accepts_the_text_of_a_recipe(name: str) -> None:
    query = read_code(BOOK.python(name, _arguments(name)))
    assert query.collection == "orders"
    assert query.pipeline


@pytest.mark.parametrize("name", NAMES)
async def test_the_text_gives_the_rows_of_the_recipe(
    shop: AsyncDatabase[Any], name: str
) -> None:
    if name == "percentiles":
        await require_server_version(shop.client, (7, 0))
    arguments = _arguments(name)
    want = await _rows(shop, BOOK.expand(name, arguments)["pipeline"])
    got = await _rows(shop, read_code(BOOK.python(name, arguments)).pipeline)
    if name == "sample_docs":
        assert len(got) == len(want) == 5
    else:
        assert _canonical(got) == _canonical(want)


@pytest.mark.parametrize("name", NAMES)
async def test_the_query_tool_prints_the_text_of_the_recipe(
    shop: AsyncDatabase[Any], name: str
) -> None:
    box = Toolbox(
        DataService(
            shop,
            Policy(mode=Mode.READ_ONLY),
            audit=MemoryAudit(),
            models={"orders": Order},
        )
    )
    arguments = _arguments(name)
    result = await box.call(
        "query", {"recipe": name, "args": arguments, "plan_only": True}
    )
    assert result["python"] == BOOK.python(name, arguments)
    assert "raw_stage" not in result["python"]


def test_the_holes_are_checked_as_for_the_pipeline() -> None:
    with pytest.raises(MalformedQueryError) as bad_field:
        BOOK.python("top_values", {"collection": "orders", "field": "$x"})
    assert "leading $" in str(bad_field.value)
    assert bad_field.value.beanie_hint
    with pytest.raises(MalformedQueryError) as missing_field:
        BOOK.python("top_values", {"collection": "orders"})
    assert "field" in str(missing_field.value)
    assert missing_field.value.beanie_hint


def test_a_text_that_is_sent_back_as_code_reads_the_same_query() -> None:
    arguments = {"collection": "orders", "field": "status", "n": 3}
    text = BOOK.python("top_values", arguments)
    assert "n=3" in text
    assert read_code(text).pipeline[-1] == {"$limit": 3}


async def test_missing_and_null_are_one_group_as_in_the_recipe() -> None:
    async with scratch_database("mcp_recipe_null") as db:
        await db["records"].insert_many(
            [
                {"item": 1},
                {"item": 2, "email": None},
                {"item": 3},
                {"item": 4},
            ]
        )
        for name in ("top_values", "duplicates", "distinct_count"):
            arguments = {"collection": "records", "field": "email"}
            want = await (
                await db["records"].aggregate(
                    BOOK.expand(name, arguments)["pipeline"]
                )
            ).to_list()
            got = await (
                await db["records"].aggregate(
                    read_code(BOOK.python(name, arguments)).pipeline
                )
            ).to_list()
            assert _canonical(got) == _canonical(want)


async def test_distinct_count_of_an_empty_collection_is_zero() -> None:
    async with scratch_database("mcp_recipe_empty") as db:
        await db.create_collection("empty")
        arguments = {"collection": "empty", "field": "email"}
        cursor = await db["empty"].aggregate(
            BOOK.expand("distinct_count", arguments)["pipeline"]
        )
        assert await cursor.to_list() == [{"distinct": 0}]


def test_a_hole_that_is_not_an_argument_is_a_recipe_error() -> None:
    book = RecipeBook()
    book.add(
        Recipe(
            "bad",
            "a text with a hole that is no argument",
            (Param("collection", "collection"),),
            {"collection": "{collection}", "pipeline": [{"$limit": 1}]},
            python="frame({collection}).limit({nope})",
        )
    )
    with pytest.raises(RecipeError) as caught:
        book.python("bad", {"collection": "orders"})
    assert "nope" in str(caught.value)
    assert caught.value.beanie_hint
