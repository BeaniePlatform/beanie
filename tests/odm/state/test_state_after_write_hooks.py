"""The snapshot is what was written, so it is taken before the after-hooks of
every write operation (insert, replace and update). What an after-hook
changes in the object counts as a change after the write and is not in the
row. What a before-hook of Update changes in the object is not written."""

from typing import Any

import pytest

from beanie import Document
from beanie.actions import Insert, Update, after_event, before_event
from tests.support.database import init

pytestmark = pytest.mark.feature


class TaggedOnUpdate(Document):
    name: str = "x"
    tag: str = ""

    @after_event(Update)
    def _tag(self):
        self.tag = "after"

    class Settings:
        use_state_management = True


class TaggedOnInsert(Document):
    name: str = "x"
    tag: str = ""

    @after_event(Insert)
    def _tag(self):
        self.tag = "after"

    class Settings:
        use_state_management = True


class RetypedOnUpdate(Document):
    name: str = "x"
    value: Any = 1

    @before_event(Update)
    def _retype(self):
        self.value = 1.0

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(
        TaggedOnUpdate, TaggedOnInsert, RetypedOnUpdate
    ) as database:
        yield database


async def test_a_field_changed_by_an_after_insert_hook_is_not_saved(database):
    document = await TaggedOnInsert(name="a").insert()
    assert document.tag == "after"
    assert document.beanie_state.is_changed is True
    stored = await TaggedOnInsert.get_pymongo_collection().find_one(
        {"_id": document.id}
    )
    assert stored["tag"] == ""


async def test_a_field_changed_by_an_after_update_hook_is_not_saved(database):
    document = await TaggedOnUpdate(name="a").insert()
    await document.set({"name": "b"})
    assert document.tag == "after"
    # the snapshot is what was written, so the tag counts as a change
    assert document.beanie_state.is_changed is True
    assert document.beanie_state.changes() == {"tag": "after"}
    stored = await TaggedOnUpdate.get_pymongo_collection().find_one(
        {"_id": document.id}
    )
    assert stored["tag"] == ""


async def test_a_before_hook_that_changes_the_type_is_not_written(database):
    document = await RetypedOnUpdate(name="a", value=1).insert()
    await document.set({"name": "b"})
    stored = await RetypedOnUpdate.get_pymongo_collection().find_one(
        {"_id": document.id}
    )
    # only the argument was written: the value stays the int it was
    assert stored["name"] == "b"
    assert type(stored["value"]) is int
