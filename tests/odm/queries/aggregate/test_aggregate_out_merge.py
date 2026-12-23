"""A pipeline that ends in `$out` or `$merge` takes no stage after it, so a
projection model, sort, skip or limit on the query is refused before the
request is sent. Before, the server answered "$out can only be the final
stage"."""

import pytest

from beanie import Document
from beanie.exceptions import BeanieError, QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature

OUT = {"$out": "copy"}
MERGE = {"$merge": {"into": "copy"}}


class Row(Document):
    number: int = 0


class Slim(Document):
    number: int = 0


@pytest.fixture
async def database():
    async with init(Row) as database:
        await Row(number=1).insert()
        yield database


@pytest.mark.parametrize("last", [OUT, MERGE], ids=["out", "merge"])
@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda q: q.sort("number"), id="sort"),
        pytest.param(lambda q: q.skip(1), id="skip"),
        pytest.param(lambda q: q.limit(1), id="limit"),
    ],
)
def test_a_stage_after_the_last_one_is_refused(database, last, build):
    query = build(Row.aggregate([{"$match": {}}, last]))

    with pytest.raises(QueryError, match="final stage") as caught:
        query.get_aggregation_pipeline()

    assert isinstance(caught.value, BeanieError)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("last", [OUT, MERGE], ids=["out", "merge"])
def test_a_projection_model_after_the_last_stage_is_refused(database, last):
    query = Row.aggregate([last], projection_model=Slim)

    with pytest.raises(QueryError, match="final stage"):
        query.get_aggregation_pipeline()


async def test_the_refusal_comes_before_the_server_is_asked(database):
    with pytest.raises(QueryError, match="final stage"):
        await Row.aggregate([OUT]).limit(1).to_list()


async def test_out_alone_runs_and_writes_the_rows(database):
    await Row.aggregate([OUT]).to_list()

    assert await database.database["copy"].count_documents({}) == 1


def test_a_pipeline_that_does_not_end_in_out_keeps_its_stages(database):
    query = Row.aggregate([{"$match": {"number": 1}}]).limit(2)

    assert query.get_aggregation_pipeline() == [
        {"$match": {"number": 1}},
        {"$limit": 2},
    ]
