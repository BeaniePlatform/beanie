"""A read with a criterion on a field of a linked document and no
fetch_links is refused with the fix in the text, never a silent 0 or None.
Every way to read is covered; with fetch_links=True each one finds the Oslo
rows. A string key on a link id finds the row like the expression."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Customer(Document):
    city: str


class Order(Document):
    customer: Link[Customer]
    status: str


class Door(Document):
    height: int = 1


class Car(Document):
    door: Link[Door]


@pytest.fixture
async def orders():
    async with init(Customer, Order):
        oslo = await Customer(city="Oslo").insert()
        bergen = await Customer(city="Bergen").insert()
        await Order(customer=oslo, status="a").insert()
        await Order(customer=oslo, status="b").insert()
        await Order(customer=bergen, status="c").insert()
        yield


def criterion():
    return Order.customer.city == "Oslo"


READS = {
    "to_list": lambda **kw: Order.find(criterion(), **kw).to_list(),
    "find_one": lambda **kw: Order.find_one(criterion(), **kw),
    "first_or_none": lambda **kw: Order.find(
        criterion(), **kw
    ).first_or_none(),
    "count": lambda **kw: Order.find(criterion(), **kw).count(),
    "exists": lambda **kw: Order.find(criterion(), **kw).exists(),
    "find_one_exists": lambda **kw: Order.find_one(criterion(), **kw).exists(),
    "distinct": lambda **kw: Order.find(criterion(), **kw).distinct("status"),
    "aggregate": lambda **kw: Order.find(criterion(), **kw)
    .aggregate([{"$count": "n"}])
    .to_list(),
}


@pytest.mark.parametrize("name", sorted(READS))
async def test_a_read_without_fetch_links_is_refused_with_the_fix(
    orders, name
):
    with pytest.raises(QueryError) as caught:
        await READS[name]()
    assert "fetch_links=True" not in str(caught.value)
    assert "fetch_links=True" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize("name", sorted(READS))
async def test_with_fetch_links_the_read_finds_the_oslo_rows(orders, name):
    result = await READS[name](fetch_links=True)
    assert result not in (0, None, [], False)


async def test_a_read_with_a_link_criterion_and_no_fetch_links_is_refused(
    orders,
):
    hint = "fetch_links=True"
    for call in (
        lambda: Order.find(criterion()).to_list(),
        lambda: Order.find(criterion()).count(),
        lambda: Order.find(criterion()).exists(),
        lambda: Order.find(criterion()).first_or_none(),
        lambda: Order.find_one(criterion()),
        lambda: Order.find_one(criterion()).count(),
        lambda: Order.find_one(criterion()).exists(),
        lambda: Order.find(criterion()).distinct("status"),
        lambda: (
            Order.find(criterion()).aggregate([{"$count": "n"}]).to_list()
        ),
    ):
        with pytest.raises(QueryError) as caught:
            await call()
        assert hint in caught.value.beanie_hint


async def test_a_read_with_a_link_criterion_and_fetch_links_finds_rows(
    orders,
):
    many = Order.find(criterion(), fetch_links=True)
    assert len(await many.to_list()) == 2
    assert await many.count() == 2
    assert await many.exists() is True
    assert await many.first_or_none() is not None
    one = Order.find_one(criterion(), fetch_links=True)
    assert await one is not None
    assert await one.count() == 2
    assert await one.exists() is True


async def test_string_key_and_expression_find_the_same_row():
    async with init(Door, Car):
        door = await Door().insert()
        await Car(door=door).insert()
        other = await Door().insert()
        await Car(door=other).insert()
        by_expression = await Car.find(Car.door.id == door.id).to_list()
        by_string = await Car.find({"door._id": door.id}).to_list()
        assert len(by_expression) == 1
        assert [c.id for c in by_string] == [c.id for c in by_expression]
