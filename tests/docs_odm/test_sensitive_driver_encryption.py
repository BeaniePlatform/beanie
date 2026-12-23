"""BEANI-2202 (row 768 D of Roman, BEANI-1978): the page `sensitive.md` says
that `Sensitive` only hides and encrypts nothing, how a `str` field reads a
stored Binary (plain pydantic, lax mode, no rule of Beanie), that
`Field(strict=True)` refuses it, and the read-modify-save warning for a field
that the driver encrypts. Each claim is checked on data."""

from typing import Any

import pytest
from bson.binary import Binary
from pydantic import Field

from beanie import Document
from beanie.exceptions import StoredDataError
from tests.support.database import init
from tests.support.process import REPOSITORY

PAGE = (REPOSITORY / "docs" / "odm" / "sensitive.md").read_text(
    encoding="utf-8"
)
SECTION = (
    PAGE[PAGE.index("## A field that the driver encrypts") :].split(
        "\n## ", 2
    )[0]
    if "## A field that the driver encrypts" in PAGE
    else ""
)


class Encrypted(Document):
    anything: Any = None
    text: str = ""
    strict_text: str = Field(default="", strict=True)

    class Settings:
        name = "docs_sensitive_enc_2202"


@pytest.fixture
async def collection():
    async with init(Encrypted):
        yield Encrypted.get_pymongo_collection()


def test_the_page_has_the_section_and_its_three_points():
    assert SECTION, "section 'A field that the driver encrypts' is missing"
    assert "encrypts nothing" in SECTION
    assert "strict=True" in SECTION
    assert "read-modify-save" in SECTION
    assert "StoredDataError" in SECTION


async def test_a_str_field_reads_binary_that_is_valid_text_as_text(collection):
    await collection.insert_one({"text": Binary(b"hello", 6)})
    assert (await Encrypted.find_one()).text == "hello"


async def test_a_str_field_refuses_binary_that_is_not_valid_text(collection):
    await collection.insert_one({"text": Binary(bytes([0xFF, 0xFE, 0x80]), 6)})
    with pytest.raises(StoredDataError):
        await Encrypted.find_one()


async def test_strict_refuses_every_binary(collection):
    await collection.insert_one({"strict_text": Binary(b"hello", 6)})
    with pytest.raises(StoredDataError):
        await Encrypted.find_one()


async def test_read_modify_save_writes_text_over_the_binary(collection):
    await collection.insert_one({"text": Binary(b"hello", 6)})
    document = await Encrypted.find_one()
    document.strict_text = "changed"
    await document.save()
    stored = await collection.find_one({})
    assert stored["text"] == "hello"
    assert not isinstance(stored["text"], Binary)


async def test_an_any_field_keeps_the_binary_on_save(collection):
    await collection.insert_one({"anything": Binary(b"hello", 6)})
    document = await Encrypted.find_one()
    assert isinstance(document.anything, Binary)
    document.text = "changed"
    await document.save()
    assert isinstance((await collection.find_one({}))["anything"], Binary)
