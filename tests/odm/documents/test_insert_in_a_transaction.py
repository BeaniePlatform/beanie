"""`insert()`, `create()`, `insert_one()` and `insert_many()` take a
`session`: in a started transaction the rows are written only when the
transaction commits. A transaction needs a replica set."""

import pytest

from beanie import Document
from tests.support.database import init, require_replica_set

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]


class Product(Document):
    name: str


@pytest.fixture
async def database():
    async with init(Product) as database:
        await require_replica_set(database.client)
        yield database


async def names():
    return sorted(
        product.name for product in await Product.find_all().to_list()
    )


async def test_the_rows_of_insert_create_and_insert_one_appear_on_commit(
    database,
):
    async with (
        database.client.start_session() as session,
        await session.start_transaction(),
    ):
        await Product(name="inserted").insert(session=session)
        await Product(name="created").create(session=session)
        await Product.insert_one(Product(name="one"), session=session)
        assert await names() == []

    assert await names() == ["created", "inserted", "one"]


async def test_the_rows_of_insert_create_and_insert_one_vanish_on_abort(
    database,
):
    async with database.client.start_session() as session:
        await session.start_transaction()
        await Product(name="inserted").insert(session=session)
        await Product(name="created").create(session=session)
        await Product.insert_one(Product(name="one"), session=session)
        await session.abort_transaction()

    assert await names() == []


async def insert_and_stop(client):
    async with (
        client.start_session() as session,
        await session.start_transaction(),
    ):
        await Product(name="inserted").insert(session=session)
        raise ValueError("stop")


async def test_a_block_that_raises_writes_nothing(database):
    with pytest.raises(ValueError, match="stop"):
        await insert_and_stop(database.client)

    assert await names() == []


async def test_the_rows_of_insert_many_appear_on_commit(database):
    async with (
        database.client.start_session() as session,
        await session.start_transaction(),
    ):
        await Product.insert_many([Product(name="x")], session=session)
        assert await names() == []

    assert await names() == ["x"]


async def test_session_is_used_by_insert_many(database):
    async with database.client.start_session() as session:
        await session.start_transaction()
        await Product.insert_many([Product(name="x")], session=session)
        await session.abort_transaction()

    assert await Product.count() == 0
