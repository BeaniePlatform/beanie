"""Where a cascade fails decides what is left (rows L10, L14): a failing
before hook stops the whole call before anything is written; without a
session the items of a list are written at the same time, their after hooks
run in the order of the list, and a failure does not stop the siblings; with a session they go one after another and the
first failure stops the rest."""

import asyncio
from typing import Annotated

import pytest
from pydantic import Field
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.actions import Insert, Save, after_event, before_event
from beanie.fields import Indexed, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Stop(Exception):
    pass


class Shop(Document):
    name: str = ""

    @before_event(Insert)
    def refuse_new_boom(self):
        if self.name == "new boom":
            raise Stop

    @before_event(Save)
    def refuse_stored_boom(self):
        if self.name == "boom":
            raise Stop


class Box(Document):
    name: str = ""
    shop: Link[Shop] | None = None
    shops: list[Link[Shop]] = Field(default_factory=list)


class Gate(Document):
    n: int = 0

    @before_event(Insert)
    def check(self):
        CALLS.append(f"gate:{self.n}")
        if self.n < 0:
            raise ValueError("negative")


class Hall(Document):
    gates: list[Link[Gate]] = Field(default_factory=list)


class Slot(Document):
    n: Annotated[int, Indexed(unique=True)] = 0

    @after_event(Insert)
    async def trace(self):
        CALLS.append(f"start:{self.n}")
        await asyncio.sleep(0.05)
        CALLS.append(f"end:{self.n}")


class Row(Document):
    slots: list[Link[Slot]] = Field(default_factory=list)
    one: Link[Slot] | None = None


@pytest.fixture(autouse=True)
def _clean_calls():
    CALLS.clear()
    yield
    CALLS.clear()


@pytest.fixture
async def shop_database():
    async with init(Shop, Box) as database:
        yield database


@pytest.fixture
async def hall_database():
    async with init(Gate, Hall) as database:
        yield database


@pytest.fixture
async def row_database():
    async with init(Slot, Row) as database:
        yield database


async def count(model) -> int:
    return await model.get_pymongo_collection().count_documents({})


async def wait_for_calls(wanted: list[str]) -> None:
    """Wait until every wanted event is in CALLS (at most five seconds)."""

    async def wait() -> None:
        while not all(call in CALLS for call in wanted):
            await asyncio.sleep(0.01)

    await asyncio.wait_for(wait(), timeout=5)


async def test_a_failing_before_hook_of_a_stored_linked_document_changes_nothing(
    shop_database,
):
    shop = await Shop(name="boom").insert()
    box = Box(name="b", shop=shop, shops=[shop])
    with pytest.raises(Stop):
        await box.insert(link_rule=WriteRules.WRITE)
    assert await count(Box) == 0


async def test_a_failing_before_hook_of_a_new_linked_document_writes_nothing(
    shop_database,
):
    box = Box(name="b", shops=[Shop(name="fine"), Shop(name="new boom")])
    with pytest.raises(Stop):
        await box.insert(link_rule=WriteRules.WRITE)
    assert await count(Box) == 0
    assert await count(Shop) == 0


async def test_with_a_session_a_failing_item_stops_the_rest(hall_database):
    hall = Hall(gates=[Gate(n=1), Gate(n=-1), Gate(n=2)])
    async with hall_database.client.start_session() as session:
        with pytest.raises(ValueError, match="negative"):
            await hall.insert(link_rule=WriteRules.WRITE, session=session)
    assert CALLS == ["gate:1", "gate:-1"]
    assert await count(Gate) == 0
    assert await count(Hall) == 0


async def test_without_a_session_the_after_hooks_of_a_list_run_one_by_one_in_list_order(
    row_database,
):
    row = Row(slots=[Slot(n=1), Slot(n=2), Slot(n=3)])
    await row.insert(link_rule=WriteRules.WRITE)
    # the writes of the items are sent together; their after hooks run one
    # after another, in the order of the list, every time
    assert CALLS == [
        "start:1",
        "end:1",
        "start:2",
        "end:2",
        "start:3",
        "end:3",
    ]
    assert await count(Slot) == 3


async def test_with_a_session_the_items_of_a_list_run_one_by_one(row_database):
    row = Row(slots=[Slot(n=1), Slot(n=2), Slot(n=3)])
    async with row_database.client.start_session() as session:
        await row.insert(link_rule=WriteRules.WRITE, session=session)
    assert CALLS == [
        "start:1",
        "end:1",
        "start:2",
        "end:2",
        "start:3",
        "end:3",
    ]


async def test_with_a_session_the_first_write_failure_stops_the_rest(
    row_database,
):
    await Slot(n=0).insert()
    row = Row(slots=[Slot(n=1), Slot(n=0), Slot(n=3)])
    async with row_database.client.start_session() as session:
        with pytest.raises(DuplicateKeyError):
            await row.insert(link_rule=WriteRules.WRITE, session=session)
    assert sorted([s.n async for s in Slot.find_all()]) == [0, 1]
    assert await count(Row) == 0


async def test_without_a_session_a_failure_does_not_stop_the_siblings(
    row_database,
):
    await Slot(n=0).insert()
    row = Row(slots=[Slot(n=1), Slot(n=0), Slot(n=3)])
    with pytest.raises(DuplicateKeyError):
        await row.insert(link_rule=WriteRules.WRITE)
    # the siblings are not stopped: their tasks go on after the error
    # reached the caller, so wait until both have ended
    await wait_for_calls(["end:1", "end:3"])
    assert sorted([s.n async for s in Slot.find_all()]) == [0, 1, 3]
    assert await count(Row) == 0


async def test_a_single_link_and_a_one_item_list_run_in_order(row_database):
    row = Row(slots=[Slot(n=1)], one=Slot(n=2))
    await row.insert(link_rule=WriteRules.WRITE)
    assert CALLS == ["start:1", "end:1", "start:2", "end:2"]
