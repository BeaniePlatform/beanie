"""An update with sort, skip or limit, or with a criterion on a linked field,
runs in two steps: read the ids the read finds (only `_id`), then write by
`{"_id": {"$in": ids}}` together with the filter the user gave. A plain update
is one command (docs/odm/update.md, "Options"; docs/odm/atomicity.md)."""

import contextlib

import pytest
from pymongo import monitoring
from pymongo.collation import Collation

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError
from beanie.fields import Link
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature

EN = Collation("en", strength=2)
CHANGED = {"$set": {"tag": "x"}}


class Recorder(monitoring.CommandListener):
    """The commands the running test sends (a real driver listener)."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.events: list[monitoring.CommandStartedEvent] = []

    @contextlib.contextmanager
    def record(self):
        self.events = []
        yield self.events

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database:
            self.events.append(event)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


RECORDER = Recorder()
monitoring.register(RECORDER)


class Step(Document):
    rank: int
    tag: str = "a"


class SoftStep(Document):
    rank: int

    class Settings:
        use_soft_delete = True


class Owner(Document):
    name: str


class Pet(Document):
    number: int
    owner: Link[Owner]


@pytest.fixture
async def rows():
    async with init(Step, SoftStep, Owner, Pet) as database:
        RECORDER.database = database.name
        await Step.insert_many([Step(rank=i) for i in range(6)])
        await SoftStep.insert_many([SoftStep(rank=i) for i in range(6)])
        owner = await Owner(name="ann").insert()
        await Pet.insert_many(
            [
                Pet(number=i, owner=Owner.link_from_id(owner.id))
                for i in range(6)
            ]
        )
        yield database


async def tags() -> dict[int, str]:
    return {item.rank: item.tag for item in await Step.find_all().to_list()}


async def changed() -> set[int]:
    return {rank for rank, tag in (await tags()).items() if tag == "x"}


async def two_cased_rows() -> None:
    await Step(rank=20, tag="q").insert()
    await Step(rank=21, tag="Q").insert()


async def test_update_changes_the_documents_that_sort_skip_and_limit_select(
    rows,
):
    await (
        Step.find(Step.tag == "a")
        .sort("-rank")
        .skip(1)
        .limit(2)
        .update(CHANGED)
    )
    assert await changed() == {4, 3}


async def test_a_selection_of_nothing_writes_nothing(rows):
    result = await Step.find(Step.tag == "a").skip(10).update(CHANGED)
    assert result is not None
    assert result.matched_count == 0
    assert set((await tags()).values()) == {"a"}


async def test_find_one_update_takes_the_document_that_sort_and_skip_pick(
    rows,
):
    await Step.find_one(Step.tag == "a", sort=[("rank", -1)], skip=1).update(
        CHANGED
    )
    assert await changed() == {4}


async def test_find_one_with_a_limit_is_refused_before_it_writes(rows):
    with pytest.raises(QueryError, match="limit"):
        Step.find_one(Step.tag == "a", sort=[("rank", -1)], limit=3)
    assert await changed() == set()


async def test_a_selection_through_links_keeps_sort_and_limit(rows):
    await (
        Pet.find(Pet.owner.name == "ann", fetch_links=True)
        .sort("-number")
        .limit(2)
        .update(Set({Pet.number: 100}))
    )
    found = sorted(pet.number for pet in await Pet.find_all().to_list())
    assert found == [0, 1, 2, 3, 100, 100]


async def test_a_plain_update_is_one_command(rows):
    with RECORDER.record() as commands:
        await Step.find(Step.tag == "a").update(CHANGED)
    assert [c.command_name for c in commands] == ["update"]


async def test_a_plain_find_one_update_is_one_command(rows):
    with RECORDER.record() as commands:
        await Step.find_one(Step.rank == 1).update(CHANGED)
    assert [c.command_name for c in commands] == ["update"]


async def test_a_write_with_a_limit_reads_the_ids_then_writes_by_them(rows):
    with RECORDER.record() as commands:
        await Step.find(Step.tag == "a").sort("rank").limit(2).update(CHANGED)
    assert [c.command_name for c in commands] == ["find", "update"]
    read, write = commands
    assert read.command["limit"] == 2
    assert read.command["sort"] == {"rank": 1}
    assert read.command["projection"] == {"_id": 1}
    ids = [
        item.id
        for item in await Step.find(Step.rank < 2).sort("rank").to_list()
    ]
    assert write.command["updates"][0]["q"] == {
        "$and": [{"tag": "a"}, {"_id": {"$in": ids}}]
    }


async def test_the_options_of_the_write_call_go_to_the_write_only(rows):
    with RECORDER.record() as commands:
        await Step.find(Step.tag == "a").limit(2).update(CHANGED, comment="w1")
    read = next(c for c in commands if c.command_name == "find")
    write = next(c for c in commands if c.command_name == "update")
    assert "comment" not in read.command
    assert write.command["comment"] == "w1"


async def test_a_write_with_sort_skip_or_limit_is_refused_for_a_bulk_writer(
    rows,
):
    with pytest.raises(QueryError) as raised:
        async with BulkWriter() as writer:
            await (
                Step.find(Step.tag == "a")
                .limit(2)
                .update(CHANGED, bulk_writer=writer)
            )
    assert "bulk_writer" in str(raised.value)
    assert set((await tags()).values()) == {"a"}


async def test_the_collation_of_the_query_is_used_by_both_steps(rows):
    await two_cased_rows()
    await (
        Step.find(Step.tag == "Q", collation=EN)
        .sort("rank")
        .limit(1)
        .update(CHANGED)
    )
    # the read matches "q" and "Q" with the collation and sort picks rank 20;
    # the write repeats the filter with the same collation
    assert await changed() == {20}


async def test_the_read_options_of_the_query_go_to_the_first_step(rows):
    with RECORDER.record() as commands:
        await (
            Step.find(
                Step.tag == "a",
                collation=EN,
                comment="c1",
                max_time_ms=5000,
            )
            .sort("rank")
            .limit(2)
            .update(CHANGED)
        )
    read = next(c for c in commands if c.command_name == "find")
    assert read.command["collation"] == EN.document
    assert read.command["comment"] == "c1"
    assert read.command["maxTimeMS"] == 5000


async def test_find_one_takes_its_collation_into_both_steps(rows):
    await two_cased_rows()
    await Step.find_one(
        Step.tag == "Q", collation=EN, sort=[("rank", 1)]
    ).update(CHANGED)
    assert await changed() == {20}


async def test_the_collation_of_the_write_call_wins_over_the_one_of_the_query(
    rows,
):
    await two_cased_rows()
    # the read picks "q" (rank 20) with the case blind collation; the write
    # asks for a case sensitive one, so its filter "Q" does not match "q"
    result = (
        await Step.find(Step.tag == "Q", collation=EN)
        .sort("rank")
        .limit(1)
        .update(CHANGED, collation=Collation("en", strength=3))
    )
    assert result is not None
    assert result.matched_count == 0
    assert "x" not in (await tags()).values()
