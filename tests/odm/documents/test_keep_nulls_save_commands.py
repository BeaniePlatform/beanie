"""`save()` of a stored document with `keep_nulls = False` writes the whole
document over the stored row: a field that is None is not in the row, an
aliased field is stored under its alias, and the None fields are read at
each save. The write is read from the stored row and from a real command
listener of the driver (it is a replacement, not an update with operators)."""

import pytest
from pydantic import Field
from pymongo import monitoring

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Plain(Document):
    name: str
    note: str | None = None

    class Settings:
        keep_nulls = False


class Aliased(Document):
    name: str
    note: str | None = Field(default=None, alias="storedNote")

    class Settings:
        keep_nulls = False


class Revised(Document):
    name: str
    note: str | None = None

    class Settings:
        keep_nulls = False
        use_revision = True


class WriteLog(monitoring.CommandListener):
    """The writes of `update` that go to the database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.writes: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if (
            event.database_name == self.database
            and event.command_name == "update"
        ):
            self.writes.extend(event.command["updates"])

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


recorder = WriteLog()
monitoring.register(recorder)


@pytest.fixture
async def database():
    async with init(Plain, Aliased, Revised) as database:
        recorder.database = database.name
        recorder.writes.clear()
        yield database


async def raw(model, document):
    return await model.get_pymongo_collection().find_one({"_id": document.id})


async def test_a_save_with_no_none_field_writes_the_whole_document(database):
    document = await Plain(name="a", note="x").insert()
    recorder.writes.clear()

    document.name = "b"
    await document.save()

    assert await raw(Plain, document) == {
        "_id": document.id,
        "name": "b",
        "note": "x",
    }
    assert len(recorder.writes) == 1
    assert recorder.writes[0]["u"] == {"name": "b", "note": "x"}


async def test_a_none_field_is_not_in_the_stored_row_after_a_save(database):
    document = await Plain(name="a", note="x").insert()
    recorder.writes.clear()

    document.note = None
    await document.save()

    assert await raw(Plain, document) == {"_id": document.id, "name": "a"}
    assert len(recorder.writes) == 1
    assert recorder.writes[0]["u"] == {"name": "a"}


async def test_an_aliased_field_is_stored_under_its_alias(database):
    document = await Aliased(name="a", storedNote="x").insert()

    document.note = "y"
    await document.save()
    assert await raw(Aliased, document) == {
        "_id": document.id,
        "name": "a",
        "storedNote": "y",
    }

    document.note = None
    await document.save()
    assert await raw(Aliased, document) == {"_id": document.id, "name": "a"}


async def test_the_none_fields_are_read_at_each_save(database):
    document = await Plain(name="a", note="x").insert()

    document.note = None
    await document.save()
    assert "note" not in await raw(Plain, document)

    document.note = "y"
    await document.save()
    assert (await raw(Plain, document))["note"] == "y"

    document.note = None
    await document.save()
    assert "note" not in await raw(Plain, document)


async def test_a_revision_class_changes_the_revision_and_drops_the_none(
    database,
):
    document = await Revised(name="a", note="x").insert()
    before = (await raw(Revised, document))["_revision_id"]

    document.note = None
    await document.save()

    stored = await raw(Revised, document)
    assert stored["_revision_id"] != before
    assert set(stored) == {"_id", "name", "_revision_id"}
