"""The pipeline given to `aggregate()` is checked at the call, before any
command is sent: a list of stages, each a dict. Anything else is a
`QueryError` with a hint, whether `aggregate` is called on the model or on a
query (docs/odm/aggregate.md)."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.commands import AggregateLog
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.unit


class Invoice(Document):
    amount: int = 0


@pytest.fixture
async def log():
    listener = AggregateLog()
    async with scratch_database("agg_arg", listeners=[listener]) as database:
        await init_on(database, Invoice)
        yield listener


BAD_PIPELINES = {
    "none": None,
    "a number": 5,
    "a text": "$match",
    "one stage, not in a list": {"$match": {}},
    "a list of numbers": [1],
    "a list with a text stage": [{"$match": {}}, "$limit"],
    "a tuple with a text stage": ({"$match": {}}, "$limit"),
    "bytes": b"$match",
}

CALLS = {
    "the model": lambda pipeline: Invoice.aggregate(pipeline),
    "a query": lambda pipeline: Invoice.find(Invoice.amount > 1).aggregate(
        pipeline
    ),
}


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("name", BAD_PIPELINES)
def test_a_pipeline_that_is_not_a_list_of_dicts_is_refused_at_the_call(
    log, call, name
):
    with pytest.raises(QueryError) as caught:
        CALLS[call](BAD_PIPELINES[name])

    assert "aggregate() takes a list of stages" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "[{'$match'" in caught.value.beanie_hint
    assert log.calls == []


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize(
    "name, make",
    [
        ("a generator", lambda: (s for s in [{"$match": {}}])),
        ("an iterator", lambda: iter([{"$match": {}}])),
    ],
)
def test_a_one_shot_pipeline_is_refused_with_the_reason(log, call, name, make):
    with pytest.raises(QueryError) as caught:
        CALLS[call](make())

    assert "the pipeline is run again by every await" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert log.calls == []


@pytest.mark.parametrize("call", CALLS)
async def test_a_tuple_of_stages_gives_the_answer_of_the_list(log, call):
    await Invoice.insert_many([Invoice(amount=n) for n in (1, 2, 3)])
    stages = [{"$match": {"amount": {"$gt": 1}}}, {"$sort": {"amount": 1}}]

    from_list = await CALLS[call](stages).to_list()
    from_tuple = await CALLS[call](tuple(stages)).to_list()

    assert [row["amount"] for row in from_tuple] == [2, 3]
    assert from_tuple == from_list


@pytest.mark.parametrize("call", CALLS)
async def test_a_list_of_dicts_still_runs(log, call):
    await Invoice(amount=3).insert()
    log.clear()

    rows = await CALLS[call]([{"$match": {"amount": 3}}]).to_list()

    assert [row["amount"] for row in rows] == [3]
