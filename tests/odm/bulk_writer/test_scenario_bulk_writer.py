"""User-facing scenarios for `BulkWriter` through the public API: ordered,
unordered, and transactional partial failures, plus write and delete link
cascades."""

from typing import Annotated

import pytest
from pymongo.errors import BulkWriteError

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.fields import DeleteRules, Indexed, Link, WriteRules
from tests.support.database import init, require_replica_set

pytestmark = pytest.mark.scenario


class Product(Document):
    name: Annotated[str, Indexed(unique=True)]
    price: float


class Customer(Document):
    name: str


class Order(Document):
    number: int
    customer: Link[Customer] | None = None


async def _product_names() -> list[str]:
    return sorted(
        product.name for product in await Product.find_all().to_list()
    )


async def _shop_counts() -> tuple[int, int]:
    return await Customer.count(), await Order.count()


async def test_docs_example_ordered() -> None:
    async with init(Product):
        await Product(name="B", price=0).insert()
        writer = BulkWriter()
        for name in ("A", "B", "C"):
            await Product.insert_one(
                Product(name=name, price=1), bulk_writer=writer
            )
        with pytest.raises(BulkWriteError):
            await writer.commit()
        assert await _product_names() == ["A", "B"]
        assert len(writer.operations) == 2


async def test_docs_example_unordered() -> None:
    async with init(Product):
        await Product(name="B", price=0).insert()
        writer = BulkWriter(ordered=False)
        for name in ("A", "B", "C"):
            await Product.insert_one(
                Product(name=name, price=1), bulk_writer=writer
            )
        with pytest.raises(BulkWriteError):
            await writer.commit()
        assert await _product_names() == ["A", "B", "C"]
        assert len(writer.operations) == 1


@pytest.mark.replica_set
async def test_docs_example_transaction() -> None:
    async with init(Product) as env:
        await require_replica_set(env.client)
        await Product(name="B", price=0).insert()
        async with env.client.start_session() as session:
            writer = BulkWriter(session=session)
            for name in ("A", "B", "C"):
                await Product.insert_one(
                    Product(name=name, price=1), bulk_writer=writer
                )
            with pytest.raises(BulkWriteError):
                async with await session.start_transaction():
                    await writer.commit()
        assert await _product_names() == ["B"]
        assert len(writer.operations) == 3


async def test_docs_example_cascade_with_a_writer() -> None:
    async with init(Customer, Order):
        ann = Customer(name="Ann")
        order = Order(number=1, customer=ann)

        writer = BulkWriter()
        await order.save(link_rule=WriteRules.WRITE, bulk_writer=writer)
        assert ann.id is not None
        assert order.id is not None
        assert await _shop_counts() == (0, 0)
        await writer.commit()
        assert await _shop_counts() == (1, 1)


async def test_docs_example_delete_cascade_with_a_writer() -> None:
    async with init(Customer, Order):
        await Order(number=1, customer=Customer(name="Ann")).insert(
            link_rule=WriteRules.WRITE
        )
        order = await Order.find_one(Order.number == 1, fetch_links=True)
        assert order is not None

        writer = BulkWriter()
        await order.delete(
            link_rule=DeleteRules.DELETE_LINKS, bulk_writer=writer
        )
        assert await _shop_counts() == (1, 1)
        await writer.commit()
        assert await _shop_counts() == (0, 0)


@pytest.mark.replica_set
async def test_docs_example_cascade_in_a_transaction() -> None:
    async with init(Customer, Order) as env:
        await require_replica_set(env.client)
        order = Order(number=1, customer=Customer(name="Ann"))
        async with (
            env.client.start_session() as session,
            await session.start_transaction(),
        ):
            writer = BulkWriter(session=session)
            await order.save(link_rule=WriteRules.WRITE, bulk_writer=writer)
            await writer.commit()
        assert await _shop_counts() == (1, 1)
