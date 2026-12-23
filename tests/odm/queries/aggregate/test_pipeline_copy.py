"""The pipeline that a caller gives is copied at the call: after
`q = Doc.aggregate(p)` a change of `p` (a stage appended, a value changed
inside a stage) changes neither what `q` holds nor what it reads (docs/odm/
aggregate.md, "The query keeps a copy of the stages you give")."""

from collections.abc import Callable
from typing import Any

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Row(Document):
    number: int


@pytest.fixture
async def database():
    async with init(Row) as database:
        await Row.insert_many([Row(number=i % 3) for i in range(9)])
        yield database


def stages() -> list[dict[str, Any]]:
    return [{"$match": {"number": 1}}, {"$project": {"_id": 0, "number": 1}}]


def change(pipeline: list[dict[str, Any]]) -> None:
    """Both kinds of change: the list, and a value inside a stage."""
    pipeline.append({"$limit": 1})
    pipeline[0]["$match"]["number"] = 2
    pipeline[1]["$project"]["extra"] = 1


ENTRIES: dict[str, Callable[[list[dict[str, Any]]], Any]] = {
    "Document.aggregate": lambda p: Row.aggregate(p),
    "find().aggregate": lambda p: Row.find().aggregate(p),
    "find(...).aggregate": lambda p: Row.find(Row.number >= 0).aggregate(p),
}


@pytest.mark.parametrize("entry", ENTRIES)
async def test_a_change_of_the_list_after_the_call_does_not_change_the_query(
    database, entry
):
    pipeline = stages()
    query = ENTRIES[entry](pipeline)
    before = query.get_aggregation_pipeline()

    change(pipeline)

    assert query.get_aggregation_pipeline() == before
    assert await Row.find().count() == 9


@pytest.mark.parametrize("entry", ENTRIES)
async def test_a_change_of_the_list_after_the_call_does_not_change_the_rows(
    database, entry
):
    pipeline = stages()
    query = ENTRIES[entry](pipeline)

    change(pipeline)

    assert await query.to_list() == [
        {"number": 1},
        {"number": 1},
        {"number": 1},
    ]
