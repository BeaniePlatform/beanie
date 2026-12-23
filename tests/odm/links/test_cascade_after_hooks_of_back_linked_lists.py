"""A write cascade whose linked documents have lists of back links: the after
hooks of the back linked documents of every item run after the database work
of the whole list, in the order of the lists, the same every time (a hook
that takes longer does not change the order)."""

import asyncio

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import Save, after_event, before_event
from beanie.fields import BackLink, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []
REPEATS = 10


class Guest(Document):
    label: str
    room: Link["Room"] | None = None

    @before_event(Save)
    def b_save(self):
        CALLS.append(f"bs guest {self.label}")

    @after_event(Save)
    async def a_save(self):
        # the first guests of a room are the slowest: a run that lets the
        # hooks overlap would end them in another order
        await asyncio.sleep(0.02 if self.label.endswith("1") else 0)
        CALLS.append(f"as guest {self.label}")


class Room(Document):
    label: str
    guests: list[BackLink[Guest]] = Field(
        default_factory=list, json_schema_extra={"original_field": "room"}
    )

    @before_event(Save)
    def b_save(self):
        CALLS.append(f"bs room {self.label}")

    @after_event(Save)
    def a_save(self):
        CALLS.append(f"as room {self.label}")


class Hotel(Document):
    label: str
    rooms: list[Link[Room]] = Field(default_factory=list)

    @before_event(Save)
    def b_save(self):
        CALLS.append(f"bs hotel {self.label}")

    @after_event(Save)
    def a_save(self):
        CALLS.append(f"as hotel {self.label}")


@pytest.fixture
async def database():
    async with init(Guest, Room, Hotel) as database:
        yield database


async def stored_hotel() -> Hotel:
    rooms = [await Room(label=name).insert() for name in ("r1", "r2")]
    for room in rooms:
        for number in (1, 2):
            await Guest(label=f"{room.label}g{number}", room=room).insert()
    hotel = await Hotel(label="h", rooms=rooms).insert()
    return await Hotel.get(hotel.id, fetch_links=True, nesting_depth=2)


async def test_the_after_hooks_of_the_back_linked_lists_run_in_list_order(
    database,
):
    for _ in range(REPEATS):
        hotel = await stored_hotel()
        CALLS.clear()
        await hotel.save(link_rule=WriteRules.WRITE)
        assert CALLS == [
            "bs hotel h",
            "bs room r1",
            "bs guest r1g1",
            "bs guest r1g2",
            "bs room r2",
            "bs guest r2g1",
            "bs guest r2g2",
            "as room r1",
            "as guest r1g1",
            "as guest r1g2",
            "as room r2",
            "as guest r2g1",
            "as guest r2g2",
            "as hotel h",
        ]
