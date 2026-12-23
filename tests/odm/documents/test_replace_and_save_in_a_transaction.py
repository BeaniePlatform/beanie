"""`save()`, `replace()` and `replace_many()` take a `session`: in a started
transaction the change appears only on commit. A transaction
needs a replica set."""

import pytest

from beanie import Document
from tests.support.database import init, require_replica_set

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]


class Product(Document):
    name: str = ""
    price: float = 1


@pytest.fixture
async def database():
    async with init(Product) as database:
        await require_replica_set(database.client)
        yield database


async def test_save_and_replace_change_the_row_only_on_commit(database):
    product = await Product(name="a").insert()

    async with database.client.start_session() as session:
        await session.start_transaction()
        product.price = 2
        await product.save(session=session)
        product.price = 3
        await product.replace(session=session)
        await session.abort_transaction()

    assert (await Product.get(product.id)).price == 1

    async with (
        database.client.start_session() as session,
        await session.start_transaction(),
    ):
        product.price = 2
        await product.save(session=session)
        product.price = 3
        await product.replace(session=session)
        assert (await Product.get(product.id)).price == 1

    assert (await Product.get(product.id)).price == 3


async def test_replace_many_changes_the_rows_only_on_commit(database):
    products = [await Product(name=name).insert() for name in ("a", "b")]

    async with database.client.start_session() as session:
        await session.start_transaction()
        for product in products:
            product.price = 200
        await Product.replace_many(products, session=session)
        await session.abort_transaction()

    assert [p.price for p in await Product.find_all().to_list()] == [1, 1]

    async with (
        database.client.start_session() as session,
        await session.start_transaction(),
    ):
        await Product.replace_many(products, session=session)

    assert [p.price for p in await Product.find_all().to_list()] == [200, 200]
