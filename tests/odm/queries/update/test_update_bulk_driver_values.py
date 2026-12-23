"""A driver argument with a value the driver refuses (`collation=5`) on a write
that is queued on a `BulkWriter` is a `QueryError` with a hint, the same as on
the write that runs at once (docs/odm/query-options.md, "Driver arguments have
free names"). The driver judges the value when the writer sends the queue, so
the error comes out of the commit, and the rows stay as they were."""

import pytest
from pymongo import WriteConcern

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError
from beanie.operators import Set
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature


class Gadget(Document):
    name: str = ""
    stock: int = 0


@pytest.fixture
async def database():
    async with init(Gadget) as database:
        await Gadget(name="lamp", stock=1).insert()
        yield database


async def stock() -> int:
    return (await Gadget.find_one(Gadget.name == "lamp")).stock


def queued_update_many(writer):
    return Gadget.find(Gadget.name == "lamp").update(
        Set({Gadget.stock: 2}), bulk_writer=writer, collation=5
    )


def queued_update_one(writer):
    return Gadget.find_one(Gadget.name == "lamp").update(
        Set({Gadget.stock: 2}), bulk_writer=writer, collation=5
    )


def queued_delete(writer):
    return Gadget.find(Gadget.name == "lamp").delete(
        bulk_writer=writer, collation=5
    )


@pytest.mark.parametrize(
    "queue", [queued_update_many, queued_update_one, queued_delete]
)
async def test_a_refused_value_on_a_queued_write_is_a_query_error(
    database, queue
):
    with pytest.raises(QueryError) as caught:
        async with BulkWriter() as writer:
            await queue(writer)

    assert "the driver refused an argument of" in str(caught.value)
    assert "collation must be a dict" in str(caught.value)
    assert "'collation'" in caught.value.beanie_hint
    assert isinstance(caught.value.__cause__, TypeError)
    assert await stock() == 1


async def test_the_write_that_runs_at_once_says_the_same(database):
    with pytest.raises(QueryError) as caught:
        await Gadget.find(Gadget.name == "lamp").update(
            Set({Gadget.stock: 2}), collation=5
        )

    assert "the driver refused an argument of update()" in str(caught.value)


async def test_a_good_value_on_a_queued_write_still_runs(database):
    async with BulkWriter() as writer:
        await Gadget.find(Gadget.name == "lamp").update(
            Set({Gadget.stock: 2}),
            bulk_writer=writer,
            collation={"locale": "en"},
        )

    assert await stock() == 2


async def test_a_queue_without_driver_arguments_gives_its_own_errors_untouched(
    database,
):
    async with BulkWriter() as writer:
        await Gadget.find(Gadget.name == "lamp").update(
            Set({Gadget.stock: 3}), bulk_writer=writer
        )

    assert await stock() == 3


async def test_a_writer_that_sends_batch_by_batch_says_the_same():
    # an unacknowledged write concern cannot go in one client bulk request
    async with scratch_database("bulk_values") as database:
        quiet = database.client.get_database(
            database.name, write_concern=WriteConcern(w=0)
        )
        await init_on(quiet, Gadget)

        with pytest.raises(QueryError) as caught:
            async with BulkWriter() as writer:
                await queued_update_many(writer)

    assert "the driver refused an argument of update()" in str(caught.value)
    assert "'collation'" in caught.value.beanie_hint
