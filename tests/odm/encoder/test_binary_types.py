"""`bytes`, `bytearray` and `memoryview` are stored as Binary subtype 0; a
query by the value finds the row."""

from collections.abc import AsyncIterator
from typing import Any

import bson
import pytest

from beanie import Document
from beanie._odm.utils.encoder import Encoder
from tests.support.database import init

pytestmark = pytest.mark.feature

VALUES = [
    pytest.param(bytearray(b"ab"), id="bytearray"),
    pytest.param(memoryview(b"ab"), id="memoryview"),
]


class Parcel(Document):
    content: dict[str, Any] = {}


@pytest.fixture
async def database() -> AsyncIterator[None]:
    async with init(Parcel):
        yield


@pytest.mark.parametrize("value", VALUES)
def test_the_value_becomes_binary_like_bytes(value):
    encoded = Encoder().encode(value)

    assert isinstance(encoded, bson.Binary)
    assert encoded.subtype == 0
    assert bytes(encoded) == b"ab"
    assert encoded == Encoder().encode(b"ab")
    assert bson.encode({"v": encoded}) == bson.encode({"v": b"ab"})


@pytest.mark.parametrize("value", VALUES)
def test_inside_a_dict_and_a_list_the_value_is_binary(value):
    encoded = Encoder().encode({"a": [value], "b": {"c": value}})

    assert encoded == {
        "a": [bson.Binary(b"ab")],
        "b": {"c": bson.Binary(b"ab")},
    }


def test_an_empty_bytearray_is_an_empty_binary():
    assert Encoder().encode(bytearray()) == bson.Binary(b"")


@pytest.mark.parametrize("value", VALUES)
async def test_a_value_in_an_untyped_field_is_stored_as_binary(
    database, value
):
    parcel = await Parcel(content={"raw": value}).insert()

    raw = await Parcel.beanie_model.pymongo_collection().find_one(
        {"_id": parcel.id}
    )

    assert raw["content"]["raw"] == b"ab"
    assert isinstance(raw["content"]["raw"], bytes)


@pytest.mark.parametrize("value", VALUES)
async def test_a_query_by_the_value_finds_the_binary(database, value):
    parcel = await Parcel(content={"raw": b"ab"}).insert()

    found = await Parcel.find({"content.raw": value}).to_list()

    assert [item.id for item in found] == [parcel.id]
