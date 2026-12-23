"""The command each read of a find query sends: a query without links reads
rows with `find`, counts and checks with their own shapes; a query with links
reads with an `aggregate` that starts with the pipeline of the query; the
session of the query reaches the driver for every read (docs/odm/find.md, "A
call builds the query, await runs it", "Counting and checking"). A real
command listener of the driver sees the commands."""

import pytest
from pydantic import BaseModel
from pymongo import monitoring

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Owner(Document):
    name: str = ""


class Pet(Document):
    name: str = ""
    age: int = 0
    owner: Link[Owner] | None = None


class PetView(BaseModel):
    name: str


class Reads(monitoring.CommandListener):
    """The read commands that go to the database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.sent: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in (
            "find",
            "aggregate",
            "distinct",
        ):
            self.sent.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


reads = Reads()
monitoring.register(reads)


@pytest.fixture
async def sent():
    async with init(Owner, Pet) as database:
        owner = await Owner(name="o").insert()
        for name in ("a", "b", "c"):
            await Pet(name=name, age=1, owner=owner).insert()
        reads.database = database.name
        reads.sent.clear()
        yield reads.sent


def _plain_query():
    return Pet.find(Pet.age == 1).sort("-name").skip(1).limit(2)


async def test_rows_send_a_find_with_filter_sort_skip_and_limit(sent):
    rows = await _plain_query().to_list()
    assert [row.name for row in rows] == ["b", "a"]
    (command,) = sent
    assert "find" in command
    assert command["filter"] == {"age": 1}
    assert command["sort"] == {"name": -1}
    assert command["skip"] == 1
    assert command["limit"] == 2


async def test_rows_send_the_projection_of_a_projection_model(sent):
    await Pet.find(Pet.age == 1).project(PetView).to_list()
    (command,) = sent
    assert command["projection"] == {"name": 1}


async def test_count_sends_the_filter_the_skip_and_the_limit(sent):
    assert await _plain_query().count() == 2
    (command,) = sent
    pipeline = command["pipeline"]
    assert pipeline[0] == {"$match": {"age": 1}}
    stages = [next(iter(stage)) for stage in pipeline]
    assert "$skip" in stages
    assert "$limit" in stages
    assert "$sort" not in stages


async def test_exists_without_skip_sends_one_row_with_only_the_id(sent):
    assert await Pet.find(Pet.age == 1).limit(5).exists() is True
    (command,) = sent
    assert command["filter"] == {"age": 1}
    assert command["projection"] == {"_id": 1}
    assert command["limit"] == 1
    # a limit of the query never changes whether a row exists
    assert "skip" not in command


@pytest.mark.parametrize("skip, found", [(2, True), (3, False)])
async def test_exists_with_a_skip_sends_the_skip(sent, skip, found):
    assert await Pet.find(Pet.age == 1).skip(skip).exists() is found
    (command,) = sent
    assert command["skip"] == skip
    assert command["limit"] == 1
    assert command["projection"] == {"_id": 1}


async def test_distinct_sends_the_distinct_command_without_sort_skip_limit(
    sent,
):
    values = await _plain_query().distinct("name")
    assert sorted(values) == ["a", "b", "c"]
    (command,) = sent
    assert command["distinct"] == Pet.get_pymongo_collection().name
    assert command["key"] == "name"
    assert command["query"] == {"age": 1}
    assert "sort" not in command
    assert "skip" not in command
    assert "limit" not in command


async def test_first_or_none_asks_for_one_row_whatever_the_limit_of_the_query(
    sent,
):
    found = await Pet.find(Pet.age == 1).sort("name").limit(3).first_or_none()
    assert found is not None
    assert found.name == "a"
    (command,) = sent
    assert command["limit"] == 1


@pytest.mark.parametrize("skip, names", [(1, ["b", "c"]), (2, ["c"])])
async def test_a_linked_query_with_a_skip_of_one_or_more_sends_the_skip(
    sent, skip, names
):
    query = Pet.find(Pet.age == 1, fetch_links=True).sort("name").skip(skip)
    assert [pet.name for pet in await query.to_list()] == names
    (command,) = sent
    assert {"$skip": skip} in command["pipeline"]


async def test_a_linked_query_with_a_limit_of_one_sends_the_limit(sent):
    query = Pet.find(Pet.age == 1, fetch_links=True).sort("name").limit(1)
    assert [pet.name for pet in await query.to_list()] == ["a"]
    (command,) = sent
    assert {"$limit": 1} in command["pipeline"]


def _linked_query():
    return (
        Pet.find(Pet.name != "zzz", fetch_links=True)
        .sort("-name")
        .skip(1)
        .limit(2)
    )


async def test_rows_send_the_built_pipeline(sent):
    query = _linked_query()
    rows = await query.to_list()
    assert [row.name for row in rows] == ["b", "a"]
    (command,) = sent
    built = query.build_aggregation_pipeline()
    # the projection of the result model, when it has one, is the tail
    assert command["pipeline"][: len(built)] == built


async def test_count_sends_the_built_pipeline_without_the_sort_and_a_count_stage(
    sent,
):
    # the order does not change a number: the sort is left out, the window
    # (skip, limit) stays
    query = _linked_query()
    assert await query.count() == 2
    built = [
        stage
        for stage in query.build_aggregation_pipeline()
        if "$sort" not in stage
    ]
    assert [c["pipeline"] for c in sent] == [[*built, {"$count": "count"}]]


async def test_exists_sends_the_built_pipeline_one_row_and_the_id(sent):
    query = _linked_query()
    assert await query.exists() is True
    assert [c["pipeline"] for c in sent] == [
        [
            *query.build_aggregation_pipeline(),
            {"$limit": 1},
            {"$project": {"_id": 1}},
        ]
    ]


async def test_distinct_sends_the_pipeline_without_sort_skip_and_limit(sent):
    query = _linked_query()
    assert sorted(await query.distinct("name")) == ["a", "b", "c"]
    (command,) = sent
    pipeline = command["pipeline"]
    stages = [next(iter(stage)) for stage in pipeline]
    assert "$sort" not in stages[: stages.index("$group")]
    assert "$skip" not in stages
    assert "$limit" not in stages
    plain = Pet.find(Pet.name != "zzz", fetch_links=True)
    prefix = plain.build_aggregation_pipeline()
    assert pipeline[: len(prefix)] == prefix


async def test_the_session_of_the_query_reaches_all_four(sent):
    client = Pet.get_pymongo_collection().database.client
    async with client.start_session() as session:
        # the session holds its server session only after its first command;
        # until then a read without a session may be given the same id
        await client.admin.command("ping", session=session)
        query = _linked_query().set_session(session)
        await query.to_list()
        await query.count()
        await query.exists()
        await query.distinct("name")
        assert len(sent) == 4
        assert {c["lsid"]["id"] for c in sent} == {session.session_id["id"]}
