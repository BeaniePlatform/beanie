"""`find().frame(session=...)` runs the aggregate in that session, and a Frame
without a session gets its own (docs/frame/reference.md "From find to Frame")."""

from typing import Any

import pytest
from pymongo import monitoring

from beanie import Document
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Note(Document):
    name: str


class SessionLog(monitoring.CommandListener):
    """The `lsid` (logical session id) of every `aggregate` the client sends."""

    def __init__(self) -> None:
        self.lsids: list[Any] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "aggregate":
            self.lsids.append(event.command.get("lsid"))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        return None

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        return None


async def test_a_frame_runs_the_aggregate_in_the_given_session():
    log = SessionLog()
    async with scratch_database("session", listeners=[log]) as scratch:
        await init_on(scratch, Note)
        async with scratch.client.start_session() as session:
            # the server session is taken when the id is read: read it first,
            # or an implicit session that is released later takes its place
            expected = session.session_id
            await Note.find().frame(session=session).to_list()
            # while this session is in use, a Frame without one gets its own
            await Note.find().frame().to_list()
    assert log.lsids[0] == expected
    assert log.lsids[1] != expected
