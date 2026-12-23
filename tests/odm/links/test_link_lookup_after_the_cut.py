"""A read with fetch_links=True, a sort and a limit cuts the rows before the
$lookup when neither the filter nor the sort reaches a link, so the server
looks up the linked documents of one page, not of the whole collection. The
result is the same as with the cut after the lookups."""

import pytest
from pymongo import monitoring

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Customer(Document):
    city: str


class Order(Document):
    customer: Link[Customer]
    n: int


class PipelineLog(monitoring.CommandListener):
    """A real command listener of the driver: the pipelines of the aggregates
    that go to the database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.pipelines: list[list[dict]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if (
            event.database_name == self.database
            and event.command_name == "aggregate"
        ):
            self.pipelines.append(event.command["pipeline"])

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass

    def kinds(self) -> list[str]:
        """The first key of each stage of the last pipeline; the stages that
        belong to the lookups are named `$lookup`, `$addFields`, ..."""
        return [next(iter(stage)) for stage in self.pipelines[-1]]


log = PipelineLog()
monitoring.register(log)


@pytest.fixture
async def shop():
    async with init(Customer, Order) as database:
        for number, city in enumerate(["Oslo", "Bergen", "Oslo", "Bergen"]):
            customer = await Customer(city=city).insert()
            await Order(customer=customer, n=number).insert()
        log.database = database.name
        log.pipelines.clear()
        yield log


def position(kinds, stage):
    return kinds.index(stage)


async def test_root_filter_and_root_sort_cut_before_the_lookups(shop):
    found = (
        await Order.find(Order.n >= 1, fetch_links=True)
        .sort("-n")
        .skip(1)
        .limit(2)
        .to_list()
    )
    kinds = shop.kinds()
    assert kinds[:4] == ["$match", "$sort", "$skip", "$limit"]
    assert "$lookup" in kinds[4:]
    assert [(order.n, order.customer.city) for order in found] == [
        (2, "Oslo"),
        (1, "Bergen"),
    ]


async def test_no_filter_and_root_sort_cut_before_the_lookups(shop):
    found = await Order.find(fetch_links=True).sort("n").limit(1).to_list()
    kinds = shop.kinds()
    assert kinds[:2] == ["$sort", "$limit"]
    assert "$lookup" in kinds[2:]
    assert [order.customer.city for order in found] == ["Oslo"]


async def test_a_sort_by_a_field_of_the_link_cuts_after_the_lookups(shop):
    found = (
        await Order.find(Order.n >= 0, fetch_links=True)
        .sort("customer.city", "-n")
        .limit(2)
        .to_list()
    )
    kinds = shop.kinds()
    assert kinds[0] == "$match"
    assert position(kinds, "$lookup") < position(kinds, "$sort")
    assert position(kinds, "$sort") < position(kinds, "$limit")
    assert [(order.customer.city, order.n) for order in found] == [
        ("Bergen", 3),
        ("Bergen", 1),
    ]


async def test_a_filter_on_the_link_keeps_all_stages_after_the_lookups(shop):
    found = (
        await Order.find(Order.customer.city == "Oslo", fetch_links=True)
        .sort("-n")
        .limit(1)
        .to_list()
    )
    kinds = shop.kinds()
    assert position(kinds, "$lookup") < position(kinds, "$match")
    assert position(kinds, "$match") < position(kinds, "$sort")
    assert [order.n for order in found] == [2]


async def test_a_filter_on_the_id_of_the_link_stays_after_the_lookups(shop):
    customer = await Customer.find_one(Customer.city == "Bergen")
    found = (
        await Order.find(Order.customer.id == customer.id, fetch_links=True)
        .sort("n")
        .limit(1)
        .to_list()
    )
    kinds = shop.kinds()
    assert position(kinds, "$lookup") < position(kinds, "$match")
    assert [order.n for order in found] == [1]


async def test_the_page_of_a_paginate_is_cut_before_the_lookups(shop):
    page = await Order.find(fetch_links=True).sort("n").paginate(limit=2)
    assert [order.n for order in page.items] == [0, 1]
    assert [order.customer.city for order in page.items] == ["Oslo", "Bergen"]
    kinds = shop.kinds()
    assert position(kinds, "$limit") < position(kinds, "$lookup")


async def test_an_expr_filter_may_read_a_link_so_it_stays_after_lookups(shop):
    found = (
        await Order.find(
            {"$expr": {"$eq": ["$customer.city", "Oslo"]}}, fetch_links=True
        )
        .sort("-n")
        .limit(1)
        .to_list()
    )
    kinds = shop.kinds()
    assert position(kinds, "$lookup") < position(kinds, "$match")
    assert [order.n for order in found] == [2]


async def test_a_link_inside_an_or_keeps_the_filter_after_the_lookups(shop):
    found = (
        await Order.find(
            {"$or": [{"n": 3}, {"customer.city": "Oslo"}]},
            fetch_links=True,
        )
        .sort("n")
        .limit(2)
        .to_list()
    )
    kinds = shop.kinds()
    assert position(kinds, "$lookup") < position(kinds, "$match")
    assert [order.n for order in found] == [0, 2]
