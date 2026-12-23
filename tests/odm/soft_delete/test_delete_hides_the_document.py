"""A soft delete marks the row and every read hides it (rows D1, D5, D28).
The mark is one `$set` of the stored key; the arguments of `delete()` (a
session, extra keyword arguments, a bulk writer) reach that write."""

import pytest
from pymongo import monitoring

from beanie import Document
from beanie.bulk import BulkWriter
from tests.support.database import init

pytestmark = pytest.mark.feature


class SoftNote(Document):
    title: str = ""
    size: int = 0

    class Settings:
        use_soft_delete = True


class UpdateLog(monitoring.CommandListener):
    """A real command listener of the driver: the write that marks a row
    (`findAndModify`), sent to the database of the running
    test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.sent: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if (
            event.database_name == self.database
            and event.command_name == "findAndModify"
        ):
            self.sent.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


log = UpdateLog()
monitoring.register(log)


@pytest.fixture
async def database():
    async with init(SoftNote) as database:
        log.database = database.name
        log.sent.clear()
        yield database


@pytest.fixture
async def notes(database):
    return [
        await SoftNote(title=title, size=size).insert()
        for title, size in [("first", 1), ("second", 2)]
    ]


async def test_the_mark_is_one_update_that_sets_the_stored_key_only(
    database, notes
):
    await notes[0].delete(comment="soft-delete-comment")

    [command] = log.sent
    assert list(command["update"]) == ["$set"]
    assert list(command["update"]["$set"]) == ["_deleted_at"]
    assert command["comment"] == "soft-delete-comment"


async def test_the_delete_runs_in_the_given_session(database, notes):
    async with database.client.start_session() as session:
        await notes[0].delete(session=session)
        expected = session.session_id

    [command] = log.sent
    assert command["lsid"] == expected


async def test_a_bulk_writer_queues_the_mark_until_the_commit(database, notes):
    writer = BulkWriter()

    result = await notes[0].delete(bulk_writer=writer)

    assert result is None
    assert notes[0].is_deleted() is False
    assert log.sent == []
    await writer.commit()
    assert notes[0].is_deleted() is True
    assert await SoftNote.get(notes[0].id) is None
