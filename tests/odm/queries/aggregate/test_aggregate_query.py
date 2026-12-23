"""`aggregate(pipeline)` on the class and on a find query: your own stages,
typed results, the cut of the documents and the cut of the groups, and the
options of the call (docs/odm/aggregate.md, "Your own pipeline", "Typed
results", "Aggregate over a find query", "Cut the result of your stages",
"Options")."""

from typing import Any

import pytest
from pydantic import BaseModel, Field
from pymongo import monitoring
from pymongo.errors import OperationFailure

from beanie import Document
from beanie.exceptions import QueryError, UsageError
from tests.support.database import init

pytestmark = pytest.mark.feature

GROUP = {"$group": {"_id": "$group", "total": {"$sum": "$price"}}}
BY_NAME = {"$group": {"_id": "$name", "p": {"$sum": "$price"}}}


class Item(Document):
    name: str = ""
    price: int = 0
    group: str = ""


class Total(BaseModel):
    id: str = Field(None, alias="_id")
    total: int


class Reading(Document):
    value: int = 0

    class Settings:
        use_cache = True


class Commands(monitoring.CommandListener):
    """The aggregate commands that go to the database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.sent: list[str] = []
        self.sessions: list[Any] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if (
            event.database_name == self.database
            and event.command_name == "aggregate"
        ):
            self.sent.append(event.command_name)
            self.sessions.append(event.command["lsid"]["id"])

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


commands = Commands()
monitoring.register(commands)


@pytest.fixture
async def database():
    async with init(Item, Reading) as database:
        commands.database = database.name
        yield database


@pytest.fixture
async def items(database):
    for n in range(1, 6):
        await Item(name=f"n{n}", price=n, group="a" if n % 2 else "b").insert()


@pytest.fixture
async def session(database):
    async with database.client.start_session() as session:
        yield session


def totals(rows):
    return {row["_id"]: row["total"] for row in rows}


# -------------------------------------------------- your own pipeline


async def test_aggregate_on_the_class(items):
    query = Item.aggregate([GROUP])

    assert query.get_aggregation_pipeline() == [GROUP]
    assert totals(await query.to_list()) == {"a": 9, "b": 6}


async def test_aggregate_with_filter(items):
    query = Item.find(Item.price >= 4).aggregate([GROUP])

    assert query.get_aggregation_pipeline() == [
        {"$match": {"price": {"$gte": 4}}},
        GROUP,
    ]
    assert totals(await query.to_list()) == {"a": 5, "b": 4}


async def test_the_pipeline_of_the_query_is_what_was_given(items):
    given = [{"$match": {"price": 2}}, {"$project": {"_id": 0, "price": 1}}]

    query = Item.aggregate(given)

    assert query.get_aggregation_pipeline() == given
    assert await query.to_list() == [{"price": 2}]


async def test_a_stage_with_a_beanie_expression_is_kept(items):
    query = Item.aggregate([{"$match": Item.price == 2}])

    assert len(await query.to_list()) == 1


async def test_aggregate_with_projection_model(items):
    query = Item.find(Item.price >= 4).aggregate(
        [GROUP], projection_model=Total
    )

    assert query.get_aggregation_pipeline() == [
        {"$match": {"price": {"$gte": 4}}},
        GROUP,
        {"$project": {"_id": 1, "total": 1}},
    ]
    seen = {row.id: row.total async for row in query}
    assert seen == {"a": 5, "b": 4}


# ------------------------------------------------------- the two cuts


async def test_find_limit_cuts_the_documents_before_the_groups(items):
    group = {"$group": {"_id": "$group", "n": {"$sum": 1}}}

    rows = (
        await Item.find().sort("price").limit(3).aggregate([group]).to_list()
    )

    assert sum(row["n"] for row in rows) == 3


async def test_limit_on_the_aggregation_cuts_the_groups(items):
    group = {"$group": {"_id": "$group", "n": {"$sum": 1}}}

    rows = await Item.find().aggregate([group]).limit(1).to_list()

    assert len(rows) == 1


async def test_sort_skip_limit_on_the_aggregation_in_fixed_order(items):
    query = Item.find().aggregate([BY_NAME]).limit(2).skip(1).sort("-p")

    rows = await query.to_list()

    assert [row["p"] for row in rows] == [4, 3]


async def test_both_places_apply(items):
    rows = (
        await Item.find()
        .sort("price")
        .limit(4)
        .aggregate([BY_NAME])
        .sort("-p")
        .limit(2)
        .to_list()
    )

    assert [row["p"] for row in rows] == [4, 3]


def test_zero_means_not_set(database):
    query = Item.find().aggregate([GROUP]).skip(0).limit(0)

    assert query.get_aggregation_pipeline() == [GROUP]


# ------------------------------------------------------------- options


async def test_aggregate_with_session(items, session):
    query = Item.find(Item.price >= 4).aggregate([GROUP], session=session)
    assert query.session == session

    query = Item.find(Item.price >= 4, session=session).aggregate([GROUP])
    assert query.session == session

    assert totals(await query.to_list()) == {"a": 5, "b": 4}


async def test_the_aggregate_command_is_sent_in_the_session(items, session):
    # the session holds its server session only after its first command
    await session.client.admin.command("ping", session=session)
    commands.sent.clear()
    commands.sessions.clear()

    await (
        Item.find(Item.price >= 4)
        .aggregate([GROUP], session=session)
        .to_list()
    )
    await Item.aggregate([GROUP]).to_list()

    assert commands.sent == ["aggregate", "aggregate"]
    assert commands.sessions[0] == session.session_id["id"]
    assert commands.sessions[1] != session.session_id["id"]


async def test_aggregate_takes_pymongo_keywords(items):
    query = Item.find().aggregate([GROUP], comment="x")

    assert totals(await query.to_list()) == {"a": 9, "b": 6}


async def test_a_keyword_the_server_refuses_is_a_query_error(items):
    # the server refuses the name; it comes out as a QueryError with the
    # error of the server as its cause
    with pytest.raises(QueryError) as caught:
        await (
            Item.find(Item.price >= 4).aggregate([GROUP], wrong=True).to_list()
        )

    assert isinstance(caught.value.__cause__, OperationFailure)


# ---------------------------------------------------------------- cache


async def test_the_cache_key_sees_the_cut(database):
    for n in range(3):
        await Reading(value=n).insert()
    group = {"$group": {"_id": "$value"}}
    commands.sent.clear()

    await Reading.aggregate([group]).to_list()
    await Reading.aggregate([group]).to_list()
    assert commands.sent == ["aggregate"]

    rows = await Reading.aggregate([group]).limit(1).to_list()
    assert len(rows) == 1
    assert commands.sent == ["aggregate", "aggregate"]

    await Reading.aggregate([group]).to_list()
    assert commands.sent == ["aggregate", "aggregate"]


async def test_two_pipelines_on_a_cached_model_do_not_answer_each_other(
    database,
):
    for n in range(3):
        await Reading(value=n).insert()
    by_value = {"$group": {"_id": "$value"}}
    in_total = {"$group": {"_id": None, "total": {"$sum": "$value"}}}
    commands.sent.clear()

    first = await Reading.aggregate([by_value]).to_list()
    second = await Reading.aggregate([in_total]).to_list()

    assert commands.sent == ["aggregate", "aggregate"]
    assert sorted(row["_id"] for row in first) == [0, 1, 2]
    assert second == [{"_id": None, "total": 3}]


async def test_await_on_aggregation_query_returns_list(items):
    rows = await Item.aggregate([GROUP])
    assert totals(rows) == {"a": 9, "b": 6}

    filtered = await Item.find(Item.price >= 4).aggregate([GROUP])
    assert totals(filtered) == {"a": 5, "b": 4}

    projected = await Item.aggregate([GROUP], projection_model=Total)
    assert {row.id: row.total for row in projected} == {"a": 9, "b": 6}

    chained = await Item.aggregate([GROUP]).sort("_id").limit(1)
    assert chained == [{"_id": "a", "total": 9}]


async def test_await_on_frame_still_raises_usage_error(items):
    with pytest.raises(UsageError, match="Frame") as caught:
        await Item.find().frame()

    assert "to_list" in caught.value.beanie_hint
