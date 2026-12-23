"""Database getters and default database resolution.

`Model.get_pymongo_database(database=None)` and
`Model.get_pymongo_collection(database=None)` follow the same precedence rule:
the explicit argument beats the active `Database()` block, and the block
beats the default database of the last `init_beanie()` call. Deprecated
settings attributes (`pymongo_db`, `pymongo_collection`) warn with their
replacements.
"""

from typing import Any

import pytest

import beanie.exceptions
from beanie import Document
from beanie.database import Database, add_database
from tests.support.database import (
    init_on,
    scratch_database,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Card(Document):
    title: str = ""

    class Settings:
        name = "database_getter_cards"


class Gadget(Document):
    name: str


@pytest.fixture
async def three_card_databases():
    async with scratch_database("getters") as default_db:
        client = default_db.client
        block_db = client[unique_database_name("getters_blk")]
        argument_db = client[unique_database_name("getters_arg")]
        await init_on(default_db, Card)
        await add_database(block_db, document_models=[Card])
        await add_database(argument_db, document_models=[Card])
        try:
            yield default_db, block_db, argument_db
        finally:
            await client.drop_database(block_db.name)
            await client.drop_database(argument_db.name)


@pytest.fixture
async def two_gadget_databases():
    async with scratch_database("default_first") as first:
        client = first.client
        second = client[unique_database_name("default_sec")]
        await init_on(first, Gadget)
        await add_database(second, document_models=[Gadget])
        try:
            yield first, second
        finally:
            await client.drop_database(second.name)


async def _stored_gadget_names(database: Any) -> list[str]:
    collection_name = Gadget.beanie_model.collection_name
    items = await database[collection_name].find({}).to_list()
    return sorted(item["name"] for item in items)


def test_the_database_is_the_default_one_without_a_block(three_card_databases):
    default_db, _, _ = three_card_databases
    assert Card.get_pymongo_database().name == default_db.name
    assert Card.get_pymongo_collection().database.name == default_db.name


def test_the_database_of_a_block_beats_the_default(three_card_databases):
    _, block_db, _ = three_card_databases
    with Database(block_db):
        assert Card.get_pymongo_database().name == block_db.name
        assert Card.get_pymongo_collection().database.name == block_db.name


def test_the_argument_beats_the_block(three_card_databases):
    _, block_db, argument_db = three_card_databases
    with Database(block_db):
        assert Card.get_pymongo_database(argument_db).name == argument_db.name
        collection = Card.get_pymongo_collection(argument_db)
        assert collection.database.name == argument_db.name


def test_pymongo_db_warns_with_the_replacement(three_card_databases):
    default_db, _, _ = three_card_databases
    with pytest.warns(DeprecationWarning, match="is deprecated") as caught:
        database = Card.beanie_model.settings.pymongo_db
    assert database.name == default_db.name
    assert any(
        "pymongo_db is deprecated, use Model.beanie_model.pymongo_database()"
        in str(warning.message)
        for warning in caught
    )


def test_pymongo_collection_warns_with_the_replacement(three_card_databases):
    with pytest.warns(DeprecationWarning, match="is deprecated") as caught:
        collection = Card.beanie_model.settings.pymongo_collection
    assert collection.name == "database_getter_cards"
    assert any(
        "pymongo_collection is deprecated, use Model.beanie_model.pymongo_collection()"
        in str(warning.message)
        for warning in caught
    )


async def test_outside_a_block_the_call_goes_to_the_default_database(
    two_gadget_databases,
):
    first, second = two_gadget_databases
    await Gadget(name="outside").insert()
    assert await _stored_gadget_names(first) == ["outside"]
    assert await _stored_gadget_names(second) == []
    found = await Gadget.find_all().to_list()
    assert [gadget.name for gadget in found] == ["outside"]


async def test_a_block_switches_the_database_for_its_code_only(
    two_gadget_databases,
):
    first, second = two_gadget_databases
    async with Database(second):
        await Gadget(name="inside").insert()
        inside = await Gadget.find_all().to_list()
        assert [gadget.name for gadget in inside] == ["inside"]
    await Gadget(name="after").insert()
    assert await _stored_gadget_names(second) == ["inside"]
    assert await _stored_gadget_names(first) == ["after"]
    outside = await Gadget.find_all().to_list()
    assert [gadget.name for gadget in outside] == ["after"]


async def test_nested_blocks_give_back_the_outer_database(
    two_gadget_databases,
):
    first, second = two_gadget_databases
    client = first.client
    third = client[unique_database_name("default_thd")]
    await add_database(third, document_models=[Gadget])
    try:
        async with Database(second):
            async with Database(third):
                await Gadget(name="innermost").insert()
            await Gadget(name="middle").insert()
        await Gadget(name="outer").insert()
        assert await _stored_gadget_names(third) == ["innermost"]
        assert await _stored_gadget_names(second) == ["middle"]
        assert await _stored_gadget_names(first) == ["outer"]
    finally:
        await client.drop_database(third.name)


async def test_the_last_init_decides_the_default_database(
    two_gadget_databases,
):
    first, second = two_gadget_databases
    await init_on(second, Gadget)
    await Gadget(name="after the second init").insert()
    assert await _stored_gadget_names(second) == ["after the second init"]
    assert await _stored_gadget_names(first) == []


async def test_the_default_database_is_the_same_after_a_block_ends(
    two_gadget_databases,
):
    first, second = two_gadget_databases
    async with Database(second):
        pass
    assert Gadget.get_pymongo_database() is first
    await Gadget(name="still first").insert()
    assert await _stored_gadget_names(first) == ["still first"]


async def test_the_strict_flag_is_gone_from_init():
    async with scratch_database("strict_flag") as unused:
        options: dict[str, Any] = {"require_use_database": True}
        with pytest.raises(TypeError, match="require_use_database"):
            await init_on(unused, Gadget, **options)


def test_the_strict_errors_are_gone():
    assert not hasattr(beanie.exceptions, "NoDatabaseError")
    assert not hasattr(beanie.exceptions, "NoDatabaseSelected")
    assert "NoDatabaseError" not in beanie.exceptions.__all__
    assert "NoDatabaseSelected" not in beanie.exceptions.__all__
