"""tests/support/indexes.py: the index state is read from the server, the listener sees the index commands of a real
client, in order, and `init_on` binds models to a database that exists."""

import pytest
from pymongo import IndexModel

from beanie import Document
from tests.support.database import init, init_on, scratch_database
from tests.support.indexes import IndexCommandLog, index_names, index_state

pytestmark = pytest.mark.unit


class Note(Document):
    title: str

    class Settings:
        indexes = [IndexModel([("title", 1)], name="by_title")]


async def test_the_log_holds_the_create_and_drop_commands_in_order():
    log = IndexCommandLog()
    async with scratch_database("commands", listeners=[log]) as database:
        await database["things"].create_index("a", name="a_1")
        await database["things"].drop_index("a_1")
        await database["things"].find_one()
    assert log.commands == [
        ("createIndexes", ["a_1"]),
        ("dropIndexes", "a_1"),
    ]


async def test_clear_forgets_what_was_seen():
    log = IndexCommandLog()
    async with scratch_database("commands", listeners=[log]) as database:
        await database["things"].create_index("a", name="a_1")
        log.clear()
        await database["things"].create_index("b", name="b_1")
    assert log.commands == [("createIndexes", ["b_1"])]


async def test_init_on_binds_models_to_a_database_that_exists():
    log = IndexCommandLog()
    async with scratch_database("commands", listeners=[log]) as database:
        await database["Note"].create_index("other", name="by_hand")
        log.clear()
        await init_on(database, Note)
        assert log.commands == [("createIndexes", ["by_title"])]
        await init_on(database, Note, allow_index_dropping=True)
        assert log.commands == [
            ("createIndexes", ["by_title"]),
            ("dropIndexes", "by_hand"),
        ]


async def test_init_on_takes_the_database_of_an_init_result():
    async with init(Note, skip_indexes=True) as thrown:
        await init_on(thrown.database, Note)
        names = sorted(await Note.get_pymongo_collection().index_information())
    assert names == ["_id_", "by_title"]


async def test_the_index_state_is_the_report_of_the_server_without_the_version():
    async with scratch_database("state") as database:
        await database["things"].create_index(
            "a", name="a_1", unique=True, sparse=True
        )
        state = await index_state(database["things"])
        names = await index_names(database["things"])
    assert state == {
        "_id_": {"key": [("_id", 1)]},
        "a_1": {"key": [("a", 1)], "unique": True, "sparse": True},
    }
    assert names == ["a_1"]
