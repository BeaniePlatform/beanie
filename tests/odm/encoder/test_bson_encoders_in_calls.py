"""The `bson_encoders` of a class apply to every value that a call of the
class writes or sends: the stored document, a query, an update. An encoder
matches a subclass of its key, and its result is what the database gets."""

from dataclasses import dataclass
from typing import Any

import pytest
from pydantic import ConfigDict

from beanie import Document
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature


@dataclass
class Tag:
    text: str


class Hot(Tag):
    """A subclass of `Tag`."""


class Paint(Document):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    tag: Any = None
    note: str = ""
    inside: dict[str, Any] = {}

    class Settings:
        bson_encoders = {Tag: lambda tag: tag.text.upper()}


async def rows() -> list[dict[str, Any]]:
    return await Paint.beanie_model.pymongo_collection().find().to_list()


async def test_an_encoder_applies_to_the_stored_document():
    async with init(Paint):
        await Paint(tag=Tag("a"), inside={"k": [Tag("b")]}).insert()
        await Paint.insert_many([Paint(tag=Tag("c"))])
        stored = await rows()
        assert sorted(row["tag"] for row in stored) == ["A", "C"]
        assert stored[0]["inside"] == {"k": ["B"]}


async def test_an_encoder_applies_to_a_query():
    async with init(Paint):
        await Paint(tag="A", note="first").insert()
        await Paint(tag="B", note="second").insert()
        found = await Paint.find(Paint.tag == Tag("b")).to_list()
        assert [row.note for row in found] == ["second"]
        found = await Paint.find({"tag": {"$in": [Tag("a")]}}).to_list()
        assert [row.note for row in found] == ["first"]
        one = await Paint.find_one(Paint.tag == Tag("a"))
        assert one is not None
        assert one.note == "first"


async def test_an_encoder_applies_to_an_update():
    async with init(Paint):
        await Paint(tag="A").insert()
        await Paint.find_one(Paint.tag == Tag("a")).update(
            Set({Paint.tag: Tag("b")})
        )
        assert [row["tag"] for row in await rows()] == ["B"]
        await Paint.find_all().update({"$set": {"tag": Tag("c")}})
        assert [row["tag"] for row in await rows()] == ["C"]
        await Paint.find_all().update_many(
            {"$set": {"inside": {"k": Tag("d")}}}
        )
        assert (await rows())[0]["inside"] == {"k": "D"}


async def test_an_encoder_matches_a_subclass_of_its_key():
    async with init(Paint):
        await Paint(tag=Hot("x")).insert()
        assert [row["tag"] for row in await rows()] == ["X"]
        assert await Paint.find_one(Paint.tag == Hot("x")) is not None
