"""`refresh()` loads the document again: the stored values win, no hook runs,
nothing is written, a class without state management refreshes too."""

from typing import Any

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.actions import (
    Insert,
    Replace,
    Save,
    SaveChanges,
    after_event,
    before_event,
)
from beanie.exceptions import StateManagementOffError
from tests.support.database import init

pytestmark = pytest.mark.feature

calls: list[str] = []


class TicketPart(BaseModel):
    across: int = 0
    down: int = 0


class Ticket(Document):
    title: str = "TEST"
    hits: int = 1
    details: dict[str, Any] = {}
    tags: list[int] = []
    part: TicketPart = TicketPart()
    fixed: int = Field(default=1, frozen=True)

    class Settings:
        use_state_management = True

    @before_event(Insert, Replace, Save, SaveChanges)
    def note_before(self):
        calls.append("before")

    @after_event(Insert, Replace, Save, SaveChanges)
    def note_after(self):
        calls.append("after")


class PlainTicket(Document):
    title: str = "o"


@pytest.fixture
async def database():
    async with init(Ticket, PlainTicket) as database:
        calls.clear()
        yield database


async def two_copies(**fields):
    stored = await Ticket(**fields).insert()
    return stored, await Ticket.get(stored.id)


async def change_stored(ticket, **values):
    await Ticket.find_one(Ticket.id == ticket.id).update({"$set": values})


async def test_refresh_takes_the_stored_values(database):
    ticket = await Ticket(title="a", hits=1).insert()
    await change_stored(ticket, title="stored", hits=5)
    assert await ticket.refresh() is None
    assert (ticket.title, ticket.hits) == ("stored", 5)


async def test_the_remote_strategy_drops_the_unsaved_change(database):
    stored, local = await two_copies()
    local.title = "foo"
    stored.hits = 100
    await stored.save()

    await local.refresh()

    assert local.title == "TEST"
    assert local.hits == 100


async def test_a_refresh_runs_no_hook_and_writes_nothing(database):
    _, local = await two_copies(hits=1)
    calls.clear()
    local.hits = 7
    row = await Ticket.get_pymongo_collection().find_one({"_id": local.id})
    await local.refresh()
    assert calls == []
    assert (
        await Ticket.get_pymongo_collection().find_one({"_id": local.id})
        == row
    )


async def test_remote_copies_every_stored_value_frozen_fields_too(database):
    _, local = await two_copies(
        details={"a": 1}, tags=[1], part=TicketPart(across=1, down=1)
    )
    part = local.part
    await Ticket.get_pymongo_collection().update_one(
        {"_id": local.id},
        {
            "$set": {
                "fixed": 9,
                "details": {"b": 2},
                "tags": [4, 5],
                "part.across": 6,
            }
        },
    )
    local.title = "unsaved edit"
    await local.refresh()
    assert local.fixed == 9
    assert local.details == {"b": 2}
    assert local.tags == [4, 5]
    assert local.title == "TEST"
    assert local.part is part
    assert (part.across, part.down) == (6, 1)


async def test_a_refresh_of_a_class_without_state_does_not_touch_the_state(
    database,
):
    stored = await PlainTicket().insert()
    stored.title = "edited"
    await stored.refresh()
    assert stored.title == "o"
    with pytest.raises(StateManagementOffError):
        _ = stored.beanie_state.saved_state
