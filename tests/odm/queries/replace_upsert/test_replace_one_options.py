"""`find_one(...).replace_one(doc)` sends the driver arguments of a write, not
those of a read: an argument of the query that a write cannot take is a
`QueryError` with a hint, the upsert and the collation of the call or of the
query reach the driver (docs/odm/update.md, "Replace the first match")."""

import pytest
from pymongo import AsyncMongoClient
from pymongo.collation import Collation
from pymongo.results import UpdateResult

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import DocumentNotFoundError, QueryError
from tests.support.database import init, init_with_client_options

pytestmark = pytest.mark.feature

CASE_BLIND = Collation(locale="en", strength=2)


class Order(Document):
    name: str = ""
    number: int = 0


class Quiet(Document):
    number: int = 0


@pytest.fixture
async def orders():
    async with init(Order) as database:
        await Order(name="abc", number=5).insert()
        yield database


async def test_a_read_argument_of_the_query_is_refused_with_a_hint(orders):
    with pytest.raises(QueryError, match="max_time_ms") as error:
        await Order.find_one(Order.number == 5, max_time_ms=100).replace_one(
            Order(name="new", number=6)
        )
    assert error.value.beanie_hint
    assert (await Order.find_one()).number == 5


async def test_upsert_of_the_call_reaches_the_driver(orders):
    result = await Order.find_one(Order.number == 99).replace_one(
        Order(name="made", number=99), upsert=True
    )
    assert result.upserted_id is not None
    assert await Order.find(Order.number == 99).count() == 1


async def test_without_upsert_nothing_is_made_and_the_call_says_so(orders):
    with pytest.raises(DocumentNotFoundError):
        await Order.find_one(Order.number == 99).replace_one(
            Order(name="made", number=99)
        )
    assert await Order.find(Order.number == 99).count() == 0


async def test_collation_of_the_query_decides_the_match(orders):
    await Order.find_one(
        Order.name == "ABC", collation=CASE_BLIND
    ).replace_one(Order(name="abc", number=7))
    assert (await Order.find_one()).number == 7


async def test_without_collation_the_case_still_matters(orders):
    with pytest.raises(DocumentNotFoundError):
        await Order.find_one(Order.name == "ABC").replace_one(
            Order(name="abc", number=2)
        )


async def test_collation_of_the_call_decides_the_match(orders):
    await Order.find_one(Order.name == "ABC").replace_one(
        Order(name="abc", number=8), collation=CASE_BLIND
    )
    assert (await Order.find_one()).number == 8


async def test_a_driver_argument_that_a_replace_does_not_take_is_wrapped(
    orders,
):
    with pytest.raises(QueryError, match="bogus") as error:
        await Order.find_one(Order.number == 5).replace_one(
            Order(name="x"), bogus=1
        )
    assert "bogus" in (error.value.beanie_hint or "")
    assert isinstance(error.value.__cause__, TypeError)


async def test_a_queued_replace_takes_upsert_and_collation(orders):
    async with BulkWriter() as writer:
        await Order.find_one(Order.number == 99).replace_one(
            Order(name="made", number=99), bulk_writer=writer, upsert=True
        )
    assert await Order.find(Order.number == 99).count() == 1


async def test_a_queued_replace_wraps_what_the_queue_cannot_take(orders):
    with pytest.raises(
        QueryError, match="bypass_document_validation"
    ) as error:
        await Order.find_one(Order.number == 5).replace_one(
            Order(name="x"),
            bulk_writer=BulkWriter(),
            bypass_document_validation=True,
        )
    assert isinstance(error.value.__cause__, TypeError)


async def test_collation_of_the_query_reaches_a_write_that_runs_in_two_steps(
    orders,
):
    # a sort makes the write two steps: the ids are read, then written
    await Order.find_one(
        Order.name == "ABC", sort="-number", collation=CASE_BLIND
    ).replace_one(Order(name="abc", number=11))
    assert (await Order.find_one()).number == 11


async def test_a_queued_replace_takes_the_collation_of_the_call(orders):
    async with BulkWriter() as writer:
        await Order.find_one(Order.name == "ABC").replace_one(
            Order(name="abc", number=12),
            bulk_writer=writer,
            collation=CASE_BLIND,
        )
    assert (await Order.find_one()).number == 12


async def test_an_awaited_replace_one_with_w0_gives_an_unacknowledged_result(
    orders,
):
    async with init_with_client_options(
        Quiet, client_options={"w": "0"}
    ) as database:
        assert isinstance(database.client, AsyncMongoClient)
        stored = await Quiet(number=1).insert()
        result = await Quiet.find_one(Quiet.id == stored.id).replace_one(
            Quiet(number=2)
        )
        assert isinstance(result.raw, UpdateResult)
        assert result.acknowledged is False
