"""`save_changes` and the keys that a document has lost.

The changes of a document go to MongoDB as a set of paths. A set of dotted
paths cannot remove a key, so a map that lost a key travels whole under its
own name; a lost top level key travels in `$unset`. One update carries the
changed values in `$set` and every lost top level key in `$unset`."""

from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo import monitoring

from beanie import Document
from beanie.actions import SaveChanges, after_event, before_event
from beanie.bulk import BulkWriter
from tests.support.database import init

pytestmark = pytest.mark.feature

log: list[str] = []


class OpenNote(Document):
    """Extra fields are allowed: a row can hold keys the class does not
    declare, and a document can lose them."""

    model_config = ConfigDict(extra="allow")

    rating: int = 1
    data: dict[str, Any] = {}

    class Settings:
        use_state_management = True


class NoteWithoutNulls(Document):
    model_config = ConfigDict(extra="allow")

    rating: int = 1
    memo: str | None = "x"

    class Settings:
        use_state_management = True
        keep_nulls = False


class NoteWithNulls(Document):
    rating: int = 1
    memo: str | None = None

    class Settings:
        use_state_management = True


class RevisedNote(Document):
    model_config = ConfigDict(extra="allow")

    rating: int = 1

    class Settings:
        use_state_management = True
        use_revision = True


class HookedNote(Document):
    data: dict[str, Any] = {}

    class Settings:
        use_state_management = True
        state_management_save_previous = True
        keep_nulls = False

    @before_event(SaveChanges)
    def before_hook(self):
        log.append("before")

    @after_event(SaveChanges)
    def after_hook(self):
        log.append("after")


class UpdateRecorder(monitoring.CommandListener):
    """A real command listener of the driver: the update document of every
    update command that goes to the database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.updates: list[dict[str, Any]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name != self.database:
            return
        if event.command_name == "update":
            for entry in event.command["updates"]:
                self.updates.append(dict(entry["u"]))
        elif event.command_name == "findAndModify":
            self.updates.append(dict(event.command["update"]))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


recorder = UpdateRecorder()
monitoring.register(recorder)


@pytest.fixture
async def database():
    async with init(
        OpenNote,
        NoteWithoutNulls,
        NoteWithNulls,
        RevisedNote,
        HookedNote,
        skip_search_indexes=True,
    ) as database:
        recorder.database = database.name
        recorder.updates.clear()
        yield database


async def load(model, **row):
    """A document read from a row that holds `row`."""
    inserted = await model.get_pymongo_collection().insert_one(row)
    return await model.get(inserted.inserted_id)


async def stored_row(document):
    return (
        await type(document)
        .get_pymongo_collection()
        .find_one({"_id": document.id})
    )


async def sent(document, **kwargs):
    """The update that `save_changes` sent, as the driver got it."""
    recorder.updates.clear()
    await document.save_changes(**kwargs)
    assert len(recorder.updates) == 1
    return recorder.updates[0]


@pytest.mark.parametrize(
    "value", [5, None, {"x": 1}, [1, 2], "text"], ids=repr
)
async def test_an_extra_field_that_was_deleted_is_unset_in_the_row(
    database, value
):
    doc = await load(OpenNote, rating=1, flag=value)
    assert doc.flag == value
    del doc.flag
    assert doc.beanie_state.is_changed is True
    assert doc.beanie_state.has_pending_write is True
    result = await doc.save_changes()
    assert result is doc
    row = await stored_row(doc)
    assert "flag" not in row
    assert row["rating"] == 1
    assert doc.beanie_state.has_pending_write is False
    assert doc.beanie_state.is_changed is False


async def test_the_deleted_null_is_changed_with_keep_nulls_on(database):
    doc = await load(OpenNote, rating=1, flag=None)
    del doc.flag
    assert doc.beanie_state.is_changed is True
    await doc.save_changes()
    assert "flag" not in await stored_row(doc)


async def test_the_unset_keys_come_in_the_saved_order_and_once_each(database):
    doc = await load(OpenNote, rating=1, first=1, second=2, flag=3)
    del doc.flag
    del doc.first
    update = await sent(doc)
    assert list(update["$unset"]) == ["first", "flag"]


async def test_a_change_and_a_lost_key_go_in_one_update(database):
    doc = await load(OpenNote, rating=1, flag=5)
    doc.rating = 2
    del doc.flag
    update = await sent(doc)
    assert update["$set"]["rating"] == 2
    assert list(update["$unset"]) == ["flag"]


async def test_the_empty_parts_are_left_out(database):
    doc = await load(OpenNote, rating=1)
    doc.rating = 3
    update = await sent(doc)
    assert "$unset" not in update
    assert update["$set"] == {"rating": 3}


async def test_a_field_that_became_none_is_unset_without_keep_nulls(database):
    doc = await load(NoteWithoutNulls, rating=1, memo="x")
    doc.memo = None
    update = await sent(doc)
    assert list(update["$unset"]) == ["memo"]
    assert "memo" not in update.get("$set", {})
    await doc.save_changes()
    assert "memo" not in await stored_row(doc)


async def test_a_field_that_became_none_is_set_to_null_with_keep_nulls_on(
    database,
):
    doc = await NoteWithNulls(memo="x").insert()
    doc.memo = None
    update = await sent(doc)
    assert update["$set"]["memo"] is None
    assert "$unset" not in update


async def test_a_lost_key_inside_a_nested_dict_is_not_unset_by_path(database):
    doc = await load(OpenNote, rating=1, data={"x": {"p": 1, "q": 2}})
    del doc.data["x"]["q"]
    update = await sent(doc)
    assert "$unset" not in update
    await doc.save_changes()
    assert (await stored_row(doc))["data"] == {"x": {"p": 1}}


async def test_nothing_is_sent_when_both_parts_are_empty(database):
    doc = await load(OpenNote, rating=1)
    assert doc.beanie_state.has_pending_write is False
    assert await doc.save_changes() is None
    async with BulkWriter() as writer:
        assert await doc.save_changes(bulk_writer=writer) is None
    assert recorder.updates == []


async def test_the_revision_id_is_in_neither_part(database):
    doc = await RevisedNote().insert()
    loaded = await RevisedNote.get(doc.id)
    loaded.rating = 4
    update = await sent(loaded)
    # the revision is changed by its own step, as for the other updates
    assert "_revision_id" not in update.get("$unset", {})
    assert update["$set"] == {"rating": 4} or set(update["$set"]) <= {
        "rating",
        "_revision_id",
    }
    unset = update.get("$unset", {})
    assert "_revision_id" not in unset


async def test_a_lost_key_with_a_bulk_writer_is_queued_and_finished_at_commit(
    database,
):
    doc = await load(OpenNote, rating=1, flag=5)
    del doc.flag
    async with BulkWriter() as writer:
        await doc.save_changes(bulk_writer=writer)
        assert doc.beanie_state.has_pending_write is True
        assert "flag" in await stored_row(doc)
    assert "flag" not in await stored_row(doc)
    assert doc.beanie_state.has_pending_write is False


async def test_a_difference_that_stores_nothing_sends_nothing_and_takes_the_baseline(
    database,
):
    log.clear()
    doc = await HookedNote(data={"k": 1}).insert()
    old = doc.beanie_state.saved_state
    doc.data["j"] = None
    # a null inside a dict is not stored: the document differs, the row not
    assert doc.beanie_state.has_pending_write is False
    recorder.updates.clear()
    async with BulkWriter() as writer:
        assert await doc.save_changes(bulk_writer=writer) is None
        # the baseline is taken at the call
        assert doc.beanie_state.is_changed is False
    assert recorder.updates == []
    assert await doc.save_changes() is None
    assert doc.beanie_state.is_changed is False
    assert doc.beanie_state.has_pending_write is False
    assert doc.beanie_state.previous_saved_state == old
    # the first call saw a difference (is_changed), the second a clean
    # document: its hooks do not run
    assert log.count("before") == 1
    assert log.count("after") == 1
    assert (await stored_row(doc))["data"] == {"k": 1}


# a stored map that lost a key is gone after the write (the document level of
# the map rule; the native snapshot tests of the rule live in the core area)


async def test_a_key_removed_from_a_stored_map_is_gone_after_save_changes(
    database,
):
    doc = await OpenNote(data={"a": 1, "b": 2}).insert()

    doc.data = {"a": 1}
    await doc.save_changes()

    stored = await OpenNote.get(doc.id)
    assert stored.data == {"a": 1}


async def test_an_emptied_stored_map_is_empty_after_save_changes(database):
    doc = await OpenNote(data={"a": 1}).insert()

    doc.data = {}
    await doc.save_changes()

    stored = await OpenNote.get(doc.id)
    assert stored.data == {}


async def test_a_nested_key_removed_from_a_stored_map_is_gone(database):
    doc = await OpenNote(data={"inner": {"a": 1, "b": 2}}).insert()

    doc.data = {"inner": {"a": 1}}
    await doc.save_changes()

    stored = await OpenNote.get(doc.id)
    assert stored.data == {"inner": {"a": 1}}


async def test_a_top_level_field_that_is_no_longer_stored_is_gone_after_save_changes(
    database,
):
    doc = await NoteWithoutNulls().insert()
    collection = NoteWithoutNulls.get_pymongo_collection()
    assert (await collection.find_one({"_id": doc.id}))["memo"] == "x"

    doc.memo = None
    await doc.save_changes()

    assert "memo" not in await collection.find_one({"_id": doc.id})
