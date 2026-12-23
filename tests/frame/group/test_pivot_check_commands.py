"""What the check of a pivot sends to the server (docs/frame/recipes.md, the
pivot): one small `aggregate` before the read, in the session of the read and
with its time limit, that holds no accumulator of the cells and asks for one
row at most. Seen with a real driver listener."""

import pytest

from beanie import Document
from beanie.agg import Sum
from tests.support.commands import AggregateLog
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Sale(Document):
    region: str
    plan: str
    amount: int = 0


@pytest.fixture
async def sales():
    log = AggregateLog()
    async with scratch_database("pvt", listeners=[log]) as database:
        await init_on(database, Sale)
        await Sale(region="north", plan="free", amount=3).insert()
        await Sale(region="north", plan="pro", amount=5).insert()
        log.clear()
        yield log


def started_session():
    """A session that is NOT bound to the code that follows: the driver puts
    the commands of a block `async with client.start_session()` in it by
    itself, so only a session that is passed explicitly proves the wiring."""
    return Sale.get_pymongo_collection().database.client.start_session()


def kinds(call):
    return [next(iter(stage)) for stage in call.pipeline]


def pivoted(**options):
    return (
        Sale.find(**options)
        .frame()
        .pivot(index="region", on="plan", value=Sum(Sale.amount))
    )


async def test_the_rows_are_asked_about_once_before_they_are_read(sales):
    rows = await pivoted().to_list()
    assert rows == [{"region": "north", "free": 3, "pro": 5}]
    check, read = sales.calls
    assert "$sum" in repr(read.pipeline)
    assert "$sum" not in repr(check.pipeline)
    assert "value" not in repr(check.pipeline)
    assert {"$limit": 1} in check.pipeline
    assert kinds(check)[-3:] == ["$match", "$limit", "$project"]


async def test_the_question_carries_the_time_limit_of_the_read(sales):
    await pivoted(max_time_ms=4321).to_list()
    check, read = sales.calls
    assert read.max_time_ms == 4321
    assert check.max_time_ms == 4321


async def test_the_question_has_no_time_limit_when_the_read_has_none(sales):
    await pivoted().to_list()
    check, read = sales.calls
    assert read.max_time_ms is None
    assert check.max_time_ms is None


async def test_the_question_is_asked_in_the_session_of_the_read(sales):
    session = started_session()
    lsid = session.session_id
    try:
        await pivoted(session=session).to_list()
    finally:
        await session.end_session()
    check, read = sales.calls
    assert read.lsid == lsid
    assert check.lsid == lsid


async def test_the_question_of_an_aggregation_query_is_asked_as_well(sales):
    await pivoted(max_time_ms=999).to_aggregation_query().to_list()
    check, _ = sales.calls
    assert check.max_time_ms == 999
    assert "$sum" not in repr(check.pipeline)


async def test_explain_that_runs_the_pipeline_asks_in_its_session_and_limit(
    sales,
):
    session = started_session()
    lsid = session.session_id
    try:
        await pivoted(session=session, max_time_ms=777).explain(
            "executionStats"
        )
    finally:
        await session.end_session()
    (check, *_) = sales.calls
    assert check.lsid == lsid
    assert check.max_time_ms == 777
    assert {"$limit": 1} in check.pipeline
