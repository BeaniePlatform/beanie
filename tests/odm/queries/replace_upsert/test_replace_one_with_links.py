"""`find_one(..., fetch_links=True).replace_one(...)` filters stored documents
in the write form so link-id criteria match the stored DBRef (`$id`) instead of
`_id`."""

import pytest

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Customer(Document):
    name: str


class Order(Document):
    customer: Link[Customer]
    total: int


@pytest.fixture
async def database():
    async with init(Customer, Order) as database:
        yield database


async def test_replace_one_matches_link_id_when_fetch_links_is_true(database):
    customer = await Customer(name="Ada").insert()
    order = await Order(customer=customer, total=10).insert()

    result = await Order.find_one(
        Order.customer.id == customer.id, fetch_links=True
    ).replace_one(Order(customer=customer, total=25))

    assert result.matched_count == 1
    assert result.modified_count == 1
    stored = await Order.get(order.id)
    assert stored is not None
    assert stored.total == 25
    assert await Order.find_all().count() == 1


async def test_replace_one_upsert_updates_existing_link_id_row_when_fetch_links_is_true(
    database,
):
    customer = await Customer(name="Ada").insert()
    order = await Order(customer=customer, total=10).insert()

    result = await Order.find_one(
        Order.customer.id == customer.id, fetch_links=True
    ).replace_one(Order(customer=customer, total=30), upsert=True)

    assert result.matched_count == 1
    assert result.modified_count == 1
    assert result.upserted_id is None
    assert await Order.find_all().count() == 1
    stored = await Order.get(order.id)
    assert stored is not None
    assert stored.total == 30


async def test_replace_one_string_link_id_filter_when_fetch_links_is_true(
    database,
):
    customer = await Customer(name="Ada").insert()
    order = await Order(customer=customer, total=10).insert()

    result = await Order.find_one(
        {"customer._id": customer.id}, fetch_links=True
    ).replace_one(Order(customer=customer, total=40))

    assert result.matched_count == 1
    assert result.modified_count == 1
    stored = await Order.get(order.id)
    assert stored is not None
    assert stored.total == 40
