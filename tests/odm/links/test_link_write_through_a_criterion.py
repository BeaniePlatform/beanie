"""update() and delete() with a criterion on a field of the linked document
run in two steps: the ids are found through the link, then the write runs by
those ids. Not atomic: see docs/odm/atomicity.md."""

import asyncio

import pytest
from pydantic import BaseModel
from pymongo import monitoring

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Customer(Document):
    city: str


class Order(Document):
    customer: Link[Customer]
    status: str


class SoftOrder(Document):
    customer: Link[Customer]

    class Settings:
        use_soft_delete = True


class StepLog(monitoring.CommandListener):
    """A real command listener of the driver: the commands of the two steps
    with the id of their session, for the database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.commands: list[tuple[str, dict | None]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in (
            "aggregate",
            "update",
            "delete",
        ):
            self.commands.append(
                (event.command_name, event.command.get("lsid"))
            )

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


log = StepLog()
monitoring.register(log)


@pytest.fixture
async def database():
    async with init(Customer, Order) as database:
        yield database


@pytest.fixture
async def soft_database():
    async with init(Customer, SoftOrder) as database:
        yield database


@pytest.fixture
async def orders(database):
    oslo = await Customer(city="Oslo").insert()
    bergen = await Customer(city="Bergen").insert()
    await Order(customer=oslo, status="new").insert()
    await Order(customer=oslo, status="new").insert()
    await Order(customer=bergen, status="new").insert()


@pytest.fixture
async def logged(database):
    oslo = await Customer(city="Oslo").insert()
    await Order(customer=oslo, status="new").insert()
    log.database = database.name
    log.commands.clear()
    return log


async def statuses_by_city():
    orders = await Order.find_all(fetch_links=True).to_list()
    return sorted((order.customer.city, order.status) for order in orders)


async def test_update_through_a_link_criterion_changes_only_the_matches(
    orders,
):
    await Order.find(Order.customer.city == "Oslo").update(
        {"$set": {"status": "sent"}}
    )
    assert await statuses_by_city() == [
        ("Bergen", "new"),
        ("Oslo", "sent"),
        ("Oslo", "sent"),
    ]


async def test_delete_through_a_link_criterion_deletes_only_the_matches(
    orders,
):
    await Order.find(Order.customer.city == "Bergen").delete()
    assert await statuses_by_city() == [("Oslo", "new"), ("Oslo", "new")]


async def test_a_link_criterion_in_a_bulk_writer_is_refused(orders):
    async with BulkWriter() as bulk:
        with pytest.raises(QueryError, match="two steps"):
            Order.find(Order.customer.city == "Oslo").update(
                {"$set": {"status": "sent"}}, bulk_writer=bulk
            )


async def test_update_through_a_link_criterion_runs_both_steps_in_the_session(
    database, logged
):
    async with database.client.start_session() as session:
        await Order.find(Order.customer.city == "Oslo").update(
            {"$set": {"status": "sent"}}, session=session
        )
        assert [name for name, _ in logged.commands] == [
            "aggregate",
            "update",
        ]
        assert {lsid["id"] for _, lsid in logged.commands} == {
            session.session_id["id"]
        }


async def test_delete_through_a_link_criterion_runs_both_steps_in_the_session(
    database, logged
):
    async with database.client.start_session() as session:
        await Order.find(
            Order.customer.city == "Oslo", session=session
        ).delete()
        assert [name for name, _ in logged.commands] == [
            "aggregate",
            "delete",
        ]
        assert {lsid["id"] for _, lsid in logged.commands} == {
            session.session_id["id"]
        }


async def test_a_session_set_on_the_write_reaches_the_read_too(
    database, logged
):
    async with database.client.start_session() as session:
        await (
            Order.find(Order.customer.city == "Oslo")
            .update({"$set": {"status": "sent"}})
            .set_session(session)
        )
        assert {lsid["id"] for _, lsid in logged.commands} == {
            session.session_id["id"]
        }


async def test_a_second_soft_delete_through_a_link_keeps_the_first_deleted_at(
    soft_database,
):
    oslo = await Customer(city="Oslo").insert()
    await SoftOrder(customer=oslo).insert()
    criterion = SoftOrder.customer.city == "Oslo"
    await SoftOrder.find(criterion).delete()
    first = [
        order.beanie_state.deleted_at
        for order in await SoftOrder.find_all(with_deleted=True).to_list()
    ]
    await asyncio.sleep(0.05)
    await SoftOrder.find(criterion, with_deleted=True).delete()
    second = [
        order.beanie_state.deleted_at
        for order in await SoftOrder.find_all(with_deleted=True).to_list()
    ]
    assert first
    assert first == second


async def test_limit_narrows_the_rows_of_a_link_write(orders):
    await (
        Order.find(Order.customer.city == "Oslo")
        .limit(1)
        .update({"$set": {"status": "sent"}})
    )
    # the same as find(...).limit(1).update(...) without a link: a write with
    # a limit changes the selected documents only
    assert await statuses_by_city() == [
        ("Bergen", "new"),
        ("Oslo", "new"),
        ("Oslo", "sent"),
    ]


async def test_a_projection_on_a_link_write_is_refused_before_a_write(orders):
    class OnlyStatus(BaseModel):
        status: str

    with pytest.raises(QueryError) as error:
        Order.find(Order.customer.city == "Oslo").project(OnlyStatus).update(
            {"$set": {"status": "sent"}}
        )
    assert "projection_model" in str(error.value)
    assert error.value.beanie_hint
    assert await statuses_by_city() == [
        ("Bergen", "new"),
        ("Oslo", "new"),
        ("Oslo", "new"),
    ]


async def test_find_one_update_through_a_link_criterion_changes_one_match(
    orders,
):
    result = await Order.find_one(Order.customer.city == "Oslo").update(
        {"$set": {"status": "sent"}}
    )
    assert result.matched_count == 1
    assert await statuses_by_city() == [
        ("Bergen", "new"),
        ("Oslo", "new"),
        ("Oslo", "sent"),
    ]


async def test_update_one_through_a_link_criterion_changes_one_match(orders):
    result = await Order.find_one(Order.customer.city == "Bergen").update_one(
        {"$set": {"status": "sent"}}
    )
    assert result.matched_count == 1
    assert await statuses_by_city() == [
        ("Bergen", "sent"),
        ("Oslo", "new"),
        ("Oslo", "new"),
    ]


async def test_find_one_update_through_a_link_criterion_without_a_match(
    orders,
):
    result = await Order.find_one(Order.customer.city == "Paris").update(
        {"$set": {"status": "sent"}}
    )
    assert result.matched_count == 0
    assert await statuses_by_city() == [
        ("Bergen", "new"),
        ("Oslo", "new"),
        ("Oslo", "new"),
    ]


async def test_find_one_delete_through_a_link_criterion_deletes_one_match(
    orders,
):
    result = await Order.find_one(Order.customer.city == "Oslo").delete()
    assert result.deleted_count == 1
    assert await statuses_by_city() == [("Bergen", "new"), ("Oslo", "new")]


async def test_delete_one_through_a_link_criterion_deletes_one_match(orders):
    result = await Order.find_one(Order.customer.city == "Bergen").delete_one()
    assert result.deleted_count == 1
    assert await statuses_by_city() == [("Oslo", "new"), ("Oslo", "new")]


async def test_a_find_one_link_criterion_in_a_bulk_writer_is_refused(orders):
    async with BulkWriter() as bulk:
        with pytest.raises(QueryError, match="two steps"):
            Order.find_one(Order.customer.city == "Oslo").update(
                {"$set": {"status": "sent"}}, bulk_writer=bulk
            )
        with pytest.raises(QueryError, match="two steps"):
            Order.find_one(Order.customer.city == "Oslo").delete(
                bulk_writer=bulk
            )


async def test_find_one_replace_through_a_link_criterion_replaces_the_row(
    orders,
):
    oslo = await Customer.find_one(Customer.city == "Oslo")
    new = Order(customer=oslo, status="replaced")
    await Order.find_one(Order.customer.city == "Bergen").replace_one(new)
    assert await statuses_by_city() == [
        ("Oslo", "new"),
        ("Oslo", "new"),
        ("Oslo", "replaced"),
    ]


async def test_upsert_through_a_link_criterion_updates_instead_of_inserting(
    orders,
):
    oslo = await Customer.find_one(Customer.city == "Oslo")
    spare = Order(customer=oslo, status="inserted")
    await Order.find(Order.customer.city == "Oslo").upsert(
        {"$set": {"status": "sent"}}, on_insert=spare
    )
    await Order.find_one(Order.customer.city == "Bergen").upsert(
        {"$set": {"status": "sent"}}, on_insert=spare
    )
    assert await statuses_by_city() == [
        ("Bergen", "sent"),
        ("Oslo", "sent"),
        ("Oslo", "sent"),
    ]
