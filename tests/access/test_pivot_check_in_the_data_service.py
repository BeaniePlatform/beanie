"""The check of a pivot in the data service (the way every tool of the MCP
server and the admin panel run a pipeline): the error is a `MalformedQueryError`
(a bad query, not a refusal of the policy), and the question carries the
time limit of the policy. The service is internal, a test reaches it only by
its own name: `DataService`, `Policy` and `Mode` are not exported."""

import pytest

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import AccessError, MalformedQueryError
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.commands import AggregateLog
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Reading(Document):
    text: str
    tag: str | int | None = None


@pytest.fixture
async def service():
    log = AggregateLog()
    async with scratch_database("pvs", listeners=[log]) as database:
        await init_on(database, Reading)
        await Reading(text="a", tag="x").insert()
        await Reading(text="b", tag="y").insert()
        policy = Policy(mode=Mode.READ_ONLY, max_time_ms=2468)
        log.clear()
        yield DataService(database, policy, models={"Reading": Reading}), log


def pipeline():
    return (
        Reading.find()
        .frame()
        .pivot(index="text", on="tag")
        .get_aggregation_pipeline()
    )


async def test_a_clash_is_a_malformed_query_and_not_an_access_error(service):
    data, _ = service
    await Reading(text="b", tag="(none)").insert()
    await Reading(text="b").insert()
    with pytest.raises(MalformedQueryError) as caught:
        await data.aggregate("Reading", pipeline())
    assert not isinstance(caught.value, AccessError)
    assert "the text '(none)'" in str(caught.value)


async def test_the_question_carries_the_time_limit_of_the_policy(service):
    data, log = service
    await data.aggregate("Reading", pipeline())
    check, read = log.calls[-2:]
    assert read.max_time_ms == 2468
    assert check.max_time_ms == 2468
    assert {"$limit": 1} in check.pipeline
