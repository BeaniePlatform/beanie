"""A step of a Frame returns a NEW Frame and never changes the one it was called
on, like a step of pandas or Polars (docs/frame/index.md "Chain steps").

The contract these tests hold:

- Every step (`filter`, `select`, `sort`, `limit`, `group_by(...).agg(...)` and
  the rest) returns a different Frame. The receiver keeps its steps, its
  columns and everything it remembers; whatever its state was (a filter that
  waits, a sort that the next sort would join), a step does not touch it.
- Two chains made from one Frame do not see each other.
- `group_by`, `time_bucket` and `bucket` return an object that is not a Frame
  yet; its `agg` gives a new Frame every time it is called, and neither the
  object nor the Frame it came from changes.
- A step that fails leaves the receiver as it was (it never changed it).
- Reading never changes a Frame: `get_aggregation_pipeline()`, running
  (`to_list`, `value`, `explain`, `to_aggregation_query`) and exports leave
  the Frame fit to run again or to take more steps.
- `set_session` returns a new Frame with that session; the receiver keeps its
  own.
- What a Frame holds by reference and cannot copy stays shared: the model, the
  database, the session, and the values a step was given (a model field, an
  expression, a function).
"""

import datetime
from copy import deepcopy
from typing import Any

import pytest
from pymongo import monitoring

from beanie import Document, agg
from beanie.database import Database, add_database
from beanie.exceptions import QueryError
from beanie.fields import Link
from beanie.queries import Frame
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature


class Measurement(Document):
    text: str = ""
    other_text: str = ""
    num: float = 0.0
    other_num: float = 0.0
    when: datetime.datetime | None = None
    numbers: list[int] = []


class Buyer(Document):
    name: str = ""


class Shipment(Document):
    weight: float = 0.0
    buyer: Link[Buyer] | None = None


@pytest.fixture
async def database():
    async with init(Measurement, Buyer, Shipment) as database:
        yield database


def new() -> Frame:
    return Frame(Measurement)


def waiting() -> Frame:
    """A Frame with a filter that has not been added to the stages yet."""
    return new().filter(Measurement.num > 1)


def sorted_by_num() -> Frame:
    """A Frame whose last step is a sort: the next sort() would join it."""
    return new().sort("num")


def grouped() -> Frame:
    return new().group_by("text").agg(n=agg.Count(), total=agg.Sum("num"))


RECEIVERS = {
    "plain": new,
    "waiting filter": waiting,
    "open sort": sorted_by_num,
    "grouped": grouped,
}


def state(frame):
    """Everything a Frame shows, as plain data: its stages, its columns, and the
    stages that three more steps (a filter, a sort, a limit) would give from it.
    A filter that waits or a sort that the next sort would join shows in those."""
    name = (frame.columns or ["id"])[0]
    return {
        "pipeline": deepcopy(frame.get_aggregation_pipeline()),
        "columns": None if frame.columns is None else list(frame.columns),
        "after a filter": frame.filter(
            {name: "probe"}
        ).get_aggregation_pipeline(),
        "after a sort": frame.sort(name).get_aggregation_pipeline(),
        "after a limit": frame.limit(1).get_aggregation_pipeline(),
        "links": frame.links,
        "session": frame.session,
        "kwargs": dict(frame.pymongo_kwargs),
    }


# a step for every kind of step; each gets a receiver that has the fields it reads
STEPS = {
    "filter": lambda f: f.filter(Measurement.num > 3),
    "filter two": lambda f: f.filter(
        Measurement.num > 3, Measurement.text == "x"
    ),
    "select": lambda f: f.select("text", "num"),
    "with_columns": lambda f: f.with_columns(double=Measurement.num * 2),
    "sort": lambda f: f.sort("-other_num"),
    "sort merge": lambda f: f.sort("text", merge=True),
    "clear_sort": lambda f: f.clear_sort(),
    "limit": lambda f: f.limit(5),
    "tail": lambda f: f.sort("other_num", merge=True).tail(5),
    "skip": lambda f: f.skip(2),
    "count": lambda f: f.count(),
    "sample": lambda f: f.sample(3),
    "top": lambda f: f.top("text", n=3),
    "group_by agg": lambda f: f.group_by("text").agg(n=agg.Count()),
    "time_bucket agg": lambda f: f.time_bucket("when", "day").agg(),
    "bucket agg": lambda f: f.bucket("num", boundaries=[0, 10, 20]).agg(),
    "pivot": lambda f: f.pivot(index="text", on="other_text"),
    "facet": lambda f: f.facet(total=lambda b: b.count("n")),
    "explode": lambda f: f.explode("numbers"),
    "drop": lambda f: f.drop("other_num"),
    "lookup": lambda f: f.lookup(Measurement, left_on="text", right_on="text"),
    "join": lambda f: f.join(Measurement, left_on="text", right_on="text"),
    "rename": lambda f: f.rename(other_num="second"),
    "unique": lambda f: f.unique("text"),
    "drop_nulls": lambda f: f.drop_nulls("when"),
    "fill_null": lambda f: f.fill_null(other_text="none"),
    "forward_fill": lambda f: f.forward_fill("num", sort="when"),
    "backward_fill": lambda f: f.backward_fill("num", sort="when"),
    "densify": lambda f: f.densify("num", step=1),
    "concat": lambda f: f.concat(Frame(Measurement)),
    "unpivot": lambda f: f.unpivot(on=["num", "other_num"], index=["text"]),
    "describe": lambda f: f.describe("num"),
    "raw_stage": lambda f: f.raw_stage({"$match": {"num": 1}}),
}
# a step that is applied to a receiver that cannot take it (the columns of a
# grouped Frame are only the group's) is left out for that receiver
GROUPED_OK = {"limit", "skip", "count", "sample", "clear_sort", "raw_stage"}


def cases():
    for receiver in RECEIVERS:
        for step in STEPS:
            if receiver == "grouped" and step not in GROUPED_OK:
                continue
            yield pytest.param(receiver, step, id=f"{receiver}-{step}")


@pytest.mark.parametrize("receiver,step", list(cases()))
def test_a_step_returns_a_new_frame_and_leaves_its_receiver_as_it_was(
    database, receiver, step
):
    base = RECEIVERS[receiver]()
    before = state(base)
    pipeline = base.get_aggregation_pipeline()
    result = STEPS[step](base)
    assert result is not base
    assert isinstance(result, Frame)
    assert state(base) == before
    assert base.get_aggregation_pipeline() == pipeline


@pytest.mark.parametrize("receiver,step", list(cases()))
def test_more_steps_on_the_new_frame_do_not_change_its_receiver(
    database, receiver, step
):
    base = RECEIVERS[receiver]()
    before = state(base)
    result = STEPS[step](base)
    result.limit(1).skip(1)
    result.raw_stage({"$match": {"x": 1}}).limit(2)
    result.clear_sort().limit(3)
    assert state(base) == before


@pytest.mark.parametrize("step", ["filter", "sort", "limit", "select"])
def test_every_step_of_a_chain_is_its_own_frame(database, step):
    first = new()
    second = STEPS[step](first)
    third = STEPS["limit"](second)
    assert len({id(first), id(second), id(third)}) == 3
    assert first.get_aggregation_pipeline() == []
    assert len(third.get_aggregation_pipeline()) >= len(
        second.get_aggregation_pipeline()
    )


def test_two_chains_from_one_base_do_not_see_each_other(database):
    base = new().group_by("text").agg(n=agg.Count())
    top = base.sort("-n").limit(10)
    rest = base.filter(agg.Col("n") > 0)
    assert base.get_aggregation_pipeline() == base.get_aggregation_pipeline()
    assert [list(s)[0] for s in base.get_aggregation_pipeline()] == [
        "$group",
        "$project",
    ]
    assert [list(s)[0] for s in top.get_aggregation_pipeline()] == [
        "$group",
        "$project",
        "$sort",
        "$limit",
    ]
    names = [list(s)[0] for s in rest.get_aggregation_pipeline()]
    assert names == ["$group", "$project", "$match"]


def test_a_sort_after_a_sort_joins_only_in_the_new_frame(database):
    base = new().sort("num")
    both = base.sort("text")
    assert base.get_aggregation_pipeline() == [{"$sort": {"num": 1}}]
    assert both.get_aggregation_pipeline() == [
        {"$sort": {"num": 1, "text": 1}}
    ]
    # a second sort from the same base is a sort of its own
    other = base.sort("-other_num")
    assert other.get_aggregation_pipeline() == [
        {"$sort": {"num": 1, "other_num": -1}}
    ]
    assert both.get_aggregation_pipeline() == [
        {"$sort": {"num": 1, "text": 1}}
    ]
    cleared = both.clear_sort()
    assert cleared.get_aggregation_pipeline() == []
    assert both.get_aggregation_pipeline() == [
        {"$sort": {"num": 1, "text": 1}}
    ]


def test_clear_sort_of_a_frame_that_is_not_sorted_is_still_a_new_frame(
    database,
):
    base = new().limit(3)
    result = base.clear_sort()
    assert result is not base
    assert result.get_aggregation_pipeline() == base.get_aggregation_pipeline()


MAKING = {
    "with_columns": lambda f: f.with_columns(made=Measurement.num * 2),
    "select": lambda f: f.select("text", made=Measurement.num),
    "rename": lambda f: f.rename(num="made"),
    "count": lambda f: f.count("made"),
    "explode index": lambda f: f.explode("numbers", index="made"),
    "lookup": lambda f: f.lookup(
        Measurement, left_on="text", right_on="text", as_="made"
    ),
    "group_by agg": lambda f: f.group_by("text").agg(made=agg.Count()),
    "time_bucket": lambda f: f.time_bucket("when", "day", as_="made").agg(),
}


@pytest.mark.parametrize("receiver", ["plain", "waiting filter", "open sort"])
@pytest.mark.parametrize("step", MAKING)
def test_a_name_a_step_made_is_known_to_the_new_frame_only(
    database, receiver, step
):
    base = RECEIVERS[receiver]()
    with pytest.raises(QueryError, match="made"):
        base.sort("made")
    result = MAKING[step](base)
    assert result.sort("made").get_aggregation_pipeline()[-1] == {
        "$sort": {"made": 1}
    }
    with pytest.raises(QueryError, match="made"):
        base.sort("made")


@pytest.mark.parametrize("receiver", ["plain", "waiting filter", "open sort"])
@pytest.mark.parametrize(
    "step",
    [
        lambda f: f.with_columns(id=Measurement.num * 2),
        lambda f: f.select("text", id=Measurement.num),
    ],
    ids=["with_columns", "select"],
)
def test_a_column_called_id_made_by_a_step_is_a_column_of_the_new_frame_only(
    database, receiver, step
):
    # `id` is the Python name of the stored `_id`: no column of the model's
    # rows, until a step makes one with that name
    base = RECEIVERS[receiver]()
    with pytest.raises(QueryError, match="not a column of the result"):
        base.sort("id")
    result = step(base)
    assert result.sort("id").get_aggregation_pipeline()[-1] == {
        "$sort": {"id": 1}
    }
    with pytest.raises(QueryError, match="not a column of the result"):
        base.sort("id")


@pytest.mark.parametrize("receiver", ["plain", "waiting filter", "open sort"])
@pytest.mark.parametrize(
    "step",
    [
        lambda f: f.drop("other_num"),
        lambda f: f.select("text", "num"),
        lambda f: f.rename(other_num="second"),
    ],
    ids=["drop", "select", "rename"],
)
def test_a_name_a_step_took_away_is_gone_from_the_new_frame_only(
    database, receiver, step
):
    base = RECEIVERS[receiver]()
    result = step(base)
    with pytest.raises(QueryError, match="other_num"):
        result.sort("other_num")
    assert base.sort("other_num").get_aggregation_pipeline()[-1] == {
        "$sort": {**_sort_of(base), "other_num": 1}
    }


def _sort_of(frame) -> dict[str, int]:
    last = frame.get_aggregation_pipeline()[-1:] or [{}]
    return dict(last[0].get("$sort", {}))


@pytest.mark.parametrize(
    "step",
    [
        lambda f: f.limit(2),
        lambda f: f.skip(1),
        lambda f: f.filter(Measurement.num > 1),
        lambda f: f.with_columns(double=Measurement.num * 2),
    ],
    ids=["limit", "skip", "filter", "with_columns"],
)
def test_the_sort_keys_of_a_new_frame_are_not_those_of_its_receiver(
    database, step
):
    base = sorted_by_num()
    result = step(base)
    result.sort("text", merge=True)
    result.sort("-other_num", merge=True)
    assert base.sort("other_num").get_aggregation_pipeline() == [
        {"$sort": {"num": 1, "other_num": 1}}
    ]


# ---------- failing steps ----------


FAILING = {
    "sort twice": lambda f: f.sort("num", "num"),
    "unknown name": lambda f: f.select("nope"),
    "filter unknown": lambda f: f.filter(agg.Col("nope") > 1),
    "facet empty": lambda f: f.facet(),
    "unknown how": lambda f: f.join(
        Measurement, left_on="text", how="sideways"
    ),
    "pivot same": lambda f: f.pivot(index="text", on="text"),
    "group twice": lambda f: f.group_by("text").agg(text=agg.Count()),
}


@pytest.mark.parametrize("name", FAILING)
@pytest.mark.parametrize("receiver", ["plain", "waiting filter", "open sort"])
def test_a_step_that_fails_leaves_the_receiver_as_it_was(
    database, name, receiver
):
    base = RECEIVERS[receiver]()
    before = state(base)
    with pytest.raises(QueryError):
        FAILING[name](base)
    assert state(base) == before


# ---------- group_by, time_bucket, bucket ----------


def test_agg_of_a_group_gives_a_new_frame_every_time(database):
    base = new().filter(Measurement.num > 1)
    group = base.group_by("text")
    one = group.agg(n=agg.Count())
    two = group.agg(total=agg.Sum("num"))
    assert one is not two
    assert one is not base
    assert one.columns == ["text", "n"]
    assert two.columns == ["text", "total"]
    assert [list(s)[0] for s in one.get_aggregation_pipeline()] == [
        "$match",
        "$group",
        "$project",
    ]
    assert base.columns is not None
    assert "n" not in base.columns
    assert [list(s)[0] for s in base.get_aggregation_pipeline()] == ["$match"]


def test_a_group_does_not_change_the_frame_it_came_from(database):
    base = waiting()
    before = state(base)
    group = base.group_by("text")
    group.agg(n=agg.Count())
    group.agg(n=agg.Count())
    assert state(base) == before


@pytest.mark.parametrize(
    "make",
    [
        lambda f: f.time_bucket("when", "day"),
        lambda f: f.bucket("num", boundaries=[0, 10]),
    ],
    ids=["time_bucket", "bucket"],
)
def test_agg_of_a_bucket_gives_a_new_frame_every_time(database, make):
    base = waiting()
    before = state(base)
    group = make(base)
    one = group.agg()
    two = group.agg(total=agg.Sum("num"))
    assert one is not two
    assert one.get_aggregation_pipeline() != two.get_aggregation_pipeline()
    assert state(base) == before


# ---------- reading ----------


def test_reading_the_pipeline_does_not_change_the_frame(database):
    base = waiting().sort("num").filter(Measurement.other_num < 5)
    before = state(base)
    first = base.get_aggregation_pipeline()
    second = base.get_aggregation_pipeline()
    assert first == second
    assert state(base) == before
    assert base.to_aggregation_query().get_aggregation_pipeline() == first
    assert state(base) == before


def test_a_filter_that_waits_is_added_after_the_pipeline_was_read(database):
    base = waiting()
    base.get_aggregation_pipeline()
    more = base.filter(Measurement.other_num < 5)
    assert more.get_aggregation_pipeline() == [
        {
            "$match": {
                "$and": [
                    {"num": {"$gt": 1}},
                    {"other_num": {"$lt": 5}},
                ]
            }
        }
    ]


def test_a_link_opened_by_a_read_is_not_kept_by_the_frame(database):
    # a model with links opens them in the last stages of the pipeline
    base = Frame(Shipment)
    before = state(base)
    first = base.get_aggregation_pipeline()
    assert base.get_aggregation_pipeline() == first
    assert state(base) == before


# ---------- session and settings ----------


async def test_set_session_returns_a_new_frame_and_the_receiver_keeps_its_own(
    database,
):
    base = new()
    async with (
        database.client.start_session() as session,
        database.client.start_session() as other,
    ):
        one = base.set_session(session)
        assert one is not base
        assert one.session is session
        assert base.session is None
        two = one.set_session(other)
        assert two.session is other
        assert one.session is session
        assert one.set_session(None).session is None


async def test_a_step_keeps_the_session_the_model_and_the_settings(database):
    async with database.client.start_session() as session:
        base = Frame(
            Measurement, ignore_cache=True, links=False, comment="x"
        ).set_session(session)
        result = base.filter(Measurement.num > 1).sort("num").limit(2)
        assert result.session is session
        assert result.document_model is Measurement
        assert result.ignore_cache is True
        assert result.links is False
        assert result.pymongo_kwargs == {"comment": "x"}
        with pytest.raises(TypeError):
            result.pymongo_kwargs["comment"] = "y"
        assert base.pymongo_kwargs == {"comment": "x"}


class AggregateLog(monitoring.CommandListener):
    """The `lsid` (logical session id) of every `aggregate` the client sends."""

    def __init__(self) -> None:
        self.lsids: list[Any] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "aggregate":
            self.lsids.append(event.command["lsid"]["id"])

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        return None

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        return None


async def test_a_frame_runs_with_the_session_it_was_given():
    log = AggregateLog()
    async with scratch_database("session", listeners=[log]) as scratch:
        await init_on(scratch, Measurement)
        async with scratch.client.start_session() as session:
            # the driver gives a session its id at the first command
            await scratch.command("ping", session=session)
            await Frame(Measurement).count("n").set_session(session).to_list()
            await Frame(Measurement).count("n").to_list()
            given = session.session_id["id"]
    assert len(log.lsids) == 2
    assert log.lsids[0] == given
    assert log.lsids[1] != given


def test_the_find_that_made_a_frame_is_not_touched_by_its_steps(database):
    find = Measurement.find(Measurement.num > 1)
    frame = find.frame()
    frame.filter(Measurement.num < 5).limit(2)
    again = find.frame()
    assert again.get_aggregation_pipeline() == frame.get_aggregation_pipeline()


# ---------- run against the database ----------


@pytest.fixture
async def rows(database):
    await Measurement.insert_many(
        [
            Measurement(text=f"t{i % 6}", num=float(i), other_num=float(i % 3))
            for i in range(30)
        ]
    )


async def test_a_base_can_be_run_in_many_ways(database, rows):
    # sort and limit on the base must not leak into it
    base = new().group_by("text").agg(n=agg.Count(), total=agg.Sum("num"))
    top = await base.sort("-total").limit(2).to_list()
    assert len(top) == 2
    everything = await base.to_list()
    assert len(everything) == 6
    over = await base.filter(agg.Col("total") > 0).to_list()
    assert len(over) == 6
    one = await base.sort("-total").limit(1).to_list()
    assert one[0]["text"] == top[0]["text"]


async def test_a_terminal_leaves_the_frame_fit_to_run_again(database, rows):
    base = new().filter(Measurement.num >= 10).sort("num")
    before = state(base)
    first = await base.to_list()
    second = await base.to_list()
    assert len(first) == len(second) == 20
    assert state(base) == before
    assert await base.count().value() == 20
    assert state(base) == before
    plan = await base.explain()
    assert isinstance(plan, dict)
    assert state(base) == before
    more = await base.limit(3).to_list()
    assert len(more) == 3
    assert len(await base.to_list()) == 20
    assert state(base) == before


async def test_a_waiting_filter_survives_a_run(database, rows):
    base = new().filter(Measurement.num >= 10)
    assert len(await base.to_list()) == 20
    narrowed = base.filter(Measurement.num < 15)
    assert len(await narrowed.to_list()) == 5
    assert len(await base.to_list()) == 20


async def test_the_value_of_a_frame_can_be_read_twice(database, rows):
    base = new().count("n")
    assert await base.value() == 30
    assert await base.value() == 30


async def test_exports_leave_the_frame_unchanged(database, rows):
    pytest.importorskip("pandas")
    base = new().filter(Measurement.num < 5).select("text", "num")
    before = state(base)
    frame = await base.to_pandas()
    assert len(frame) == 5
    assert state(base) == before
    assert len(await base.to_pandas()) == 5


async def test_the_steps_of_a_frame_run_in_the_database_it_was_made_in(
    database,
):
    async with scratch_database("other") as other:
        await add_database(other, document_models=[Measurement])
        await Measurement(text="main", num=1).insert()
        async with Database(other):
            await Measurement(text="other", num=2).insert()
            base = new()
        result = base.filter(Measurement.num > 0).sort("num").limit(5)
        rows = await result.to_list()
        assert [row["text"] for row in rows] == ["other"]
        rows = await base.to_list()
        assert [row["text"] for row in rows] == ["other"]
