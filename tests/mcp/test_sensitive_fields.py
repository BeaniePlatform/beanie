"""Feature tests verifying MCP tools do not hide Sensitive fields or expose a reveal argument."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import Sensitive
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init

pytestmark = pytest.mark.feature


class CardPart(BaseModel):
    pan: Sensitive[str]
    brand: str


class Guest(Document):
    name: str
    mail: Sensitive[str]
    cards: list[CardPart] = []


def _collection_name() -> str:
    name = Guest.beanie_model.collection_name
    assert name is not None
    return name


def _toolbox(db: AsyncDatabase[Any]) -> Toolbox:
    from tests.support.mcp import LocalAssistant

    return LocalAssistant(
        db, f"{_collection_name()}:view,query", models=[Guest]
    ).box


@pytest.fixture
async def guests() -> AsyncIterator[AsyncDatabase[Any]]:
    async with init(
        Guest, skip_indexes=True, skip_search_indexes=True
    ) as handle:
        await Guest(
            name="ann",
            mail=Sensitive("ann@x.io"),
            cards=[CardPart(pan=Sensitive("4111"), brand="visa")],
        ).insert()
        await Guest(name="bob", mail=Sensitive("bob@x.io")).insert()
        yield handle.database


async def test_a_query_returns_the_value_of_a_sensitive_field(
    guests: AsyncDatabase[Any],
) -> None:
    box = _toolbox(guests)
    answer = await box.call("query", {"collection": _collection_name()})
    assert {d["mail"] for d in answer["documents"]} == {
        "ann@x.io",
        "bob@x.io",
    }
    ann = next(d for d in answer["documents"] if d["name"] == "ann")
    assert ann["cards"][0]["pan"] == "4111"
    assert "hidden_note" not in answer


async def test_a_filter_on_a_sensitive_field_is_not_refused_or_removed(
    guests: AsyncDatabase[Any],
) -> None:
    box = _toolbox(guests)
    answer = await box.call(
        "query",
        {
            "collection": _collection_name(),
            "pipeline": [{"$match": {"mail": "ann@x.io"}}],
        },
    )
    assert [d["name"] for d in answer["documents"]] == ["ann"]
    assert not any("hidden" in note for note in answer.get("notes", []))


async def test_a_sort_and_a_group_may_name_a_sensitive_field(
    guests: AsyncDatabase[Any],
) -> None:
    box = _toolbox(guests)
    answer = await box.call(
        "query",
        {
            "collection": _collection_name(),
            "pipeline": [{"$sort": {"mail": -1}}, {"$limit": 1}],
        },
    )
    assert [d["name"] for d in answer["documents"]] == ["bob"]
    grouped = await box.call(
        "query",
        {
            "collection": _collection_name(),
            "pipeline": [{"$group": {"_id": "$mail", "total": {"$sum": 1}}}],
        },
    )
    assert {d["_id"] for d in grouped["documents"]} == {"ann@x.io", "bob@x.io"}


def test_the_tools_have_no_reveal_argument(
    guests: AsyncDatabase[Any],
) -> None:
    box = _toolbox(guests)
    for tool in box.tools():
        properties = tool.schema.get("properties", {})
        assert "reveal" not in properties, tool.name
        assert "reveal" not in tool.description.lower(), tool.name
