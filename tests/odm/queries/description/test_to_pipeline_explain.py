"""`FindMany.to_pipeline()` gives the list of stages that the rows read of the
query would send, and sends nothing; `FindMany.explain(verbosity=...)` gives
the raw dict of the server for the command that the rows read sends: an
`aggregate` for a query with links, a `find` for any other (docs/odm/find.md,
"See what a query sends")."""

import pytest
from pydantic import BaseModel
from pymongo import monitoring

from beanie import Document
from beanie.exceptions import QueryError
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


class Loose(Document):
    name: str = ""

    model_config = {"extra": "allow"}


class Commands(monitoring.CommandListener):
    """The commands that go to the database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.names: list[str] = []
        self.explained: list[dict] = []
        self.ids: list[bytes] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name != self.database:
            return
        if event.command_name in ("find", "aggregate", "count", "distinct"):
            self.names.append(event.command_name)
        if event.command_name == "explain":
            self.explained.append(dict(event.command))
            self.ids.append(bytes(event.command["lsid"]["id"]))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


commands = Commands()
monitoring.register(commands)


@pytest.fixture
async def seen():
    async with init(Owner, Pet, Loose) as database:
        owner = await Owner(name="o").insert()
        for name in ("a", "b", "c"):
            await Pet(name=name, age=1, owner=owner).insert()
        commands.database = database.name
        commands.names.clear()
        commands.explained.clear()
        commands.ids.clear()
        yield commands


def test_to_pipeline_of_a_query_with_links_is_the_stages_of_its_plan(seen):
    query = Pet.find(Pet.age == 1, fetch_links=True).sort("-name")

    stages = [next(iter(stage)) for stage in query.to_pipeline()]

    assert stages == [
        "$match",
        "$sort",
        "$lookup",
        "$unwind",
        "$addFields",
        "$project",
        "$project",
    ]


def test_to_pipeline_of_a_plain_query_is_the_pipeline_it_would_send_as_one(
    seen,
):
    query = Pet.find(Pet.age == 1).sort("-name").skip(1).limit(2)
    stages = query.to_pipeline()
    assert stages[0] == {"$match": {"age": 1}}
    assert stages[:-1] == query.build_aggregation_pipeline()
    assert next(iter(stages[-1])) == "$project"


def test_to_pipeline_ends_with_the_projection_of_the_result_model(seen):
    stages = Pet.find(Pet.age == 1).project(PetView).to_pipeline()
    assert stages[-1] == {"$project": {"name": 1}}


def test_to_pipeline_returns_a_list_that_the_caller_may_change(seen):
    query = Pet.find(Pet.age == 1)
    query.to_pipeline().append({"$limit": 1})
    assert {"$limit": 1} not in query.to_pipeline()


def test_to_pipeline_sends_nothing(seen):
    Pet.find(Pet.age == 1, fetch_links=True).to_pipeline()
    Pet.find(Pet.age == 1).to_pipeline()
    assert seen.names == []


async def test_explain_of_a_plain_query_explains_a_find(seen):
    plan_of_server = await Pet.find(Pet.age == 1).sort("name").explain()
    assert "queryPlanner" in plan_of_server
    (command,) = seen.explained
    assert command["verbosity"] == "queryPlanner"
    inner = command["explain"]
    assert inner["find"] == Pet.get_pymongo_collection().name
    assert inner["filter"] == {"age": 1}
    assert inner["sort"] == {"name": 1}
    assert seen.names == []


async def test_explain_of_a_query_with_links_explains_an_aggregate(seen):
    plan_of_server = await Pet.find(Pet.age == 1, fetch_links=True).explain(
        "executionStats"
    )
    assert isinstance(plan_of_server, dict)
    (command,) = seen.explained
    assert command["verbosity"] == "executionStats"
    inner = command["explain"]
    assert inner["aggregate"] == Pet.get_pymongo_collection().name
    assert (
        inner["pipeline"]
        == Pet.find(Pet.age == 1, fetch_links=True).to_pipeline()
    )


async def test_explain_of_a_find_repeats_the_options_of_the_run(seen):
    query = Pet.find(
        Pet.age == 1,
        max_time_ms=5000,
        comment="x",
        batch_size=5,
        hint=[("_id", 1)],
        let={"low": 0},
    )
    await query.explain()
    (command,) = seen.explained
    inner = command["explain"]
    assert inner["maxTimeMS"] == 5000
    assert inner["comment"] == "x"
    assert inner["batchSize"] == 5
    assert inner["hint"] == {"_id": 1}
    assert inner["let"] == {"low": 0}


async def test_explain_of_an_aggregate_repeats_the_options_of_the_run(seen):
    query = Pet.find(
        Pet.age == 1,
        fetch_links=True,
        max_time_ms=5000,
        comment="x",
        batch_size=5,
        allow_disk_use=True,
        let={"low": 0},
    )
    await query.explain()
    (command,) = seen.explained
    inner = command["explain"]
    assert inner["maxTimeMS"] == 5000
    assert inner["comment"] == "x"
    assert inner["allowDiskUse"] is True
    assert inner["let"] == {"low": 0}
    assert inner["cursor"] == {"batchSize": 5}


async def test_a_variable_of_let_is_known_to_the_explained_command(seen):
    query = Pet.find({"$expr": {"$gt": ["$age", "$$low"]}}, let={"low": 0})
    assert len(await query.to_list()) == 3
    assert "queryPlanner" in await query.explain()


def test_to_pipeline_of_a_model_without_a_projection_has_no_project_stage(
    seen,
):
    stages = Loose.find().to_pipeline()
    assert not any("$project" in stage for stage in stages)


async def test_explain_gives_the_session_to_the_driver(seen):
    client = Pet.get_pymongo_collection().database.client
    async with client.start_session() as session:
        # the session holds its server session after its first command
        await client.admin.command("ping", session=session)
        await Pet.find(Pet.age == 1).set_session(session).explain()
        assert seen.ids == [bytes(session.session_id["id"])]


async def test_a_verbosity_that_the_server_does_not_know_is_refused(seen):
    with pytest.raises(QueryError) as caught:
        await Pet.find(Pet.age == 1).explain("everything")
    assert "queryPlanner" in str(caught.value)
    assert seen.explained == []


async def test_explain_of_a_find_gives_its_skip_limit_and_projection(seen):
    await Pet.find(Pet.age == 1).skip(1).limit(2).project(PetView).explain()
    (command,) = seen.explained
    inner = command["explain"]
    assert inner["skip"] == 1
    assert inner["limit"] == 2
    assert inner["projection"] == {"name": 1}


async def test_explain_of_a_find_without_them_leaves_them_out(seen):
    await Pet.find(Pet.age == 1).explain()
    (command,) = seen.explained
    inner = command["explain"]
    assert "skip" not in inner
    assert "limit" not in inner
    assert "sort" not in inner


async def test_explain_of_a_find_without_a_projection_leaves_it_out(seen):
    await Loose.find().explain()
    (command,) = seen.explained
    assert "projection" not in command["explain"]


async def test_explain_repeats_the_oplog_replay_flag_of_the_run(seen):
    query = Pet.find(Pet.age == 1, oplog_replay=True)
    assert len(await query.to_list()) == 3
    await query.explain()
    (command,) = seen.explained
    assert command["explain"]["oplogReplay"] is True
    assert "oplog_replay" not in command["explain"]
