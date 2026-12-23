"""A client that may write everywhere is still refused a write to a View, with the hint to write to its source."""

from __future__ import annotations

from typing import Any

import pytest

from beanie import Document, View
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.scenario

pytest.importorskip("mcp")

EVERYTHING = "*:view,query,add,change,delete"


class Cup(Document):
    colour: str
    size: int = 0

    class Settings:
        name = "wv_cups"


class BigCup(View):
    colour: str

    class Settings:
        name = "wv_big_cups"
        source = Cup
        pipeline = [{"$match": {"size": {"$gte": 10}}}]


# a View is not typed as a Document yet in the model lists of the tools
MODELS: list[Any] = [Cup, BigCup]

ARGUMENTS: dict[str, dict[str, Any]] = {
    "insert": {
        "way": "object",
        "step": "insert",
        "collection": "wv_big_cups",
        "documents": [{"colour": "green"}],
    },
    "change by object": {
        "way": "object",
        "step": "change",
        "collection": "wv_big_cups",
        "filter": {"colour": "blue"},
        "set": {"colour": "green"},
        "expected_count": 1,
    },
    "update by query": {
        "way": "query",
        "step": "update",
        "collection": "wv_big_cups",
        "filter": {"colour": "blue"},
        "update": {"$set": {"colour": "green"}},
        "expected_count": 1,
    },
    "delete": {
        "way": "query",
        "step": "delete",
        "collection": "wv_big_cups",
        "filter": {"colour": "blue"},
        "expected_count": 1,
    },
}


@pytest.mark.parametrize("name", sorted(ARGUMENTS))
async def test_every_write_to_a_view_is_refused_with_the_hint(
    name: str,
) -> None:
    async with scratch_database("wv_view") as database:
        await init_on(database, Cup, BigCup, skip_indexes=True)
        await database["wv_cups"].insert_many(
            [{"colour": "blue", "size": 12}, {"colour": "red", "size": 1}]
        )
        box = LocalAssistant(database, EVERYTHING, models=MODELS)
        answer = await box.call("change", ARGUMENTS[name])
        assert_refused(answer, "BigCup is a view", "read only")
        assert "Write to the source collection of the view" in answer["hint"]
        assert await database["wv_cups"].count_documents({}) == 2
        assert (
            await database["wv_cups"].count_documents({"colour": "blue"}) == 1
        )
        assert await database["wv_big_cups"].count_documents({}) == 1
