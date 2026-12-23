"""`save()` with `link_rule=WriteRules.WRITE` and a `session`: every write of
the owner and of the linked documents goes out in that session."""

import pytest
from pydantic import Field
from pymongo import monitoring

from beanie import Document
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Pane(Document):
    label: str = ""


class Gate(Document):
    label: str = ""


class Cottage(Document):
    label: str = ""
    window: Link[Pane] | None = None
    doors: list[Link[Gate]] = Field(default_factory=list)


class SessionLog(monitoring.CommandListener):
    """The session id of every update that goes to the database of the
    running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.sessions: list[object] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in (
            "update",
            "findAndModify",
        ):
            self.sessions.append(event.command.get("lsid"))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


recorder = SessionLog()
monitoring.register(recorder)


@pytest.fixture
async def database():
    async with init(Pane, Gate, Cottage) as database:
        recorder.database = database.name
        yield database


async def make_cottage():
    window = await Pane(label="w").insert()
    door_a = await Gate(label="a").insert()
    door_b = await Gate(label="b").insert()
    cottage = await Cottage(
        label="h", window=window, doors=[door_a, door_b]
    ).insert()
    return await Cottage.get(cottage.id, fetch_links=True)


async def test_every_write_runs_in_the_given_session(database):
    cottage = await make_cottage()
    cottage.window.label = "w2"
    cottage.doors[0].label = "a2"
    recorder.sessions.clear()

    async with database.client.start_session() as session:
        await cottage.save(link_rule=WriteRules.WRITE, session=session)
        expected = session.session_id

    assert len(recorder.sessions) >= 4
    assert all(lsid == expected for lsid in recorder.sessions)
