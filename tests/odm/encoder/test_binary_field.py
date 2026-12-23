"""A `BsonBinary` field: what it takes, how it is dumped as JSON (base64),
its JSON schema and the round trip through the database."""

import base64
from collections.abc import AsyncIterator

import bson
import pytest
from pydantic import BaseModel, ValidationError
from pymongo.asynchronous.database import AsyncDatabase as Database

from beanie import Document
from beanie.fields import BsonBinary
from tests.support.database import init

pytestmark = pytest.mark.unit

RAW = b"\xff\xfe"
TEXT = "//4="


class Blob(BaseModel):
    data: BsonBinary


class BlobDoc(Document):
    data: BsonBinary


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    async with init(BlobDoc) as thrown:
        yield thrown.database


def test_the_json_dump_is_base64():
    assert Blob(data=RAW).model_dump_json() == '{"data":"//4="}'
    assert Blob(data=RAW).model_dump(mode="json") == {"data": TEXT}


def test_the_python_dump_keeps_the_binary():
    dumped = Blob(data=RAW).model_dump()
    assert dumped == {"data": bson.Binary(RAW)}
    assert isinstance(dumped["data"], bson.Binary)


def test_the_json_subtype_is_lost_in_the_base64_text():
    assert Blob(data=bson.Binary(b"\xff", 5)).model_dump_json() == (
        '{"data":"/w=="}'
    )


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_the_json_schema_is_a_base64_string(mode):
    schema = Blob.model_json_schema(mode=mode)
    assert schema["properties"]["data"] == {
        "type": "string",
        "format": "base64",
        "title": "Data",
    }


def test_json_is_read_as_base64():
    assert Blob.model_validate_json('{"data": "//4="}').data == bson.Binary(
        RAW
    )


def test_a_python_dict_with_base64_text_is_read_as_base64():
    assert Blob.model_validate({"data": TEXT}).data == bson.Binary(RAW)


@pytest.mark.parametrize(
    "value",
    [RAW, bytearray(RAW), memoryview(RAW), bson.Binary(RAW), b"\xff\xfe"],
)
def test_raw_bytes_are_taken_as_they_are(value):
    result = Blob(data=value).data
    assert type(result) is bson.Binary
    assert result == bson.Binary(RAW)


def test_a_binary_keeps_its_subtype_and_its_identity():
    given = bson.Binary(b"x", 5)
    assert Blob(data=given).data.subtype == 5
    assert Blob(data=given).data is given


def test_text_that_is_valid_base64_is_decoded():
    assert Blob(data="abcd").data == bson.Binary(b"i\xb7\x1d")
    assert Blob(data="//4=").data == bson.Binary(b"\xff\xfe")


def test_bytes_and_a_binary_of_the_same_bytes_are_equal_values():
    assert Blob(data=b"x") == Blob(data=bson.Binary(b"x"))


@pytest.mark.parametrize("bad", ["not base64!", "abc", "//4"])
def test_a_text_that_breaks_the_padding_rule_is_refused(bad):
    with pytest.raises(ValidationError, match="Base64 decoding error") as e:
        Blob(data=bad)
    assert e.value.errors()[0]["type"] == "binary_needs_base64"
    assert "for example '//4='" in str(e.value)


@pytest.mark.parametrize(
    "value, type_name", [(5, "int"), (None, "NoneType"), ([1, 2], "list")]
)
def test_a_value_that_is_not_bytes_is_refused_with_an_example(
    value, type_name
):
    with pytest.raises(ValidationError) as e:
        Blob(data=value)
    assert e.value.errors()[0]["type"] == "binary_needs_bytes"
    assert (
        f"a binary field takes bytes (or a bson.Binary, or base64 text), "
        f"got {type_name}. Example: b'abc'." in str(e.value)
    )


@pytest.mark.parametrize("value", [RAW, bson.Binary(b"test")])
async def test_the_bytes_survive_the_database_round_trip(database, value):
    created = await BlobDoc(data=value).insert()
    again = await BlobDoc.get(created.id)
    assert again.data == bson.Binary(bytes(value))
    row = await BlobDoc.beanie_model.pymongo_collection().find_one(
        {"_id": created.id}
    )
    assert row["data"] == bytes(value)
    expected = base64.b64encode(bytes(value)).decode()
    assert again.model_dump_json(exclude={"id", "revision_id"}) == (
        '{"data":"' + expected + '"}'
    )


async def test_a_subtype_is_stored_and_read_back(database):
    created = await BlobDoc(data=bson.Binary(b"x", 5)).insert()
    again = await BlobDoc.get(created.id)
    assert again.data.subtype == 5
    row = await BlobDoc.beanie_model.pymongo_collection().find_one(
        {"_id": created.id}
    )
    assert row["data"].subtype == 5


def test_a_document_survives_a_dump_and_a_validate():
    for value in (bson.Binary(b"test"), b"test"):
        original = BlobDoc(data=value)
        again = BlobDoc.model_validate(original.model_dump())
        assert again == original
