"""The first step of a write through a link: a condition on the id of the
link runs in one step whatever fetch_links says, and the read of the ids
never reads the query cache and never loads whole documents. A write of one
document reads one id, a write of many documents reads every id. A failing
read of the ids names the database and the collection."""

import pymongo.errors
import pytest
from pymongo import monitoring

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import BeanieError, QueryError
from beanie.fields import Link
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class Customer(Document):
    city: str


class Order(Document):
    customer: Link[Customer]
    status: str

    class Settings:
        use_cache = True


class Owner(Document):
    name: str


class Pet(Document):
    name: str
    owner: Link[Owner]


class CommandLog(monitoring.CommandListener):
    """A real command listener of the driver: the aggregate, update and
    delete commands of the database of the running test, with their stages."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.commands: list[tuple[str, dict]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in (
            "aggregate",
            "update",
            "delete",
        ):
            self.commands.append((event.command_name, event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass

    def names(self) -> list[str]:
        return [name for name, _ in self.commands]


log = CommandLog()
monitoring.register(log)


@pytest.fixture
async def shop():
    async with init(Customer, Order) as database:
        oslo = await Customer(city="Oslo").insert()
        bergen = await Customer(city="Bergen").insert()
        await Order(customer=oslo, status="new").insert()
        await Order(customer=bergen, status="new").insert()
        log.database = database.name
        log.commands.clear()
        yield oslo, bergen, log


@pytest.fixture
async def pets():
    async with init(Owner, Pet) as database:
        owner = await Owner(name="ann").insert()
        for name in ("rex", "tom", "kit"):
            await Pet(name=name, owner=owner).insert()
        log.database = database.name
        log.commands.clear()
        yield log


async def statuses():
    orders = await Order.find_all(
        fetch_links=True, ignore_cache=True
    ).to_list()
    return sorted((order.customer.city, order.status) for order in orders)


@pytest.mark.parametrize("fetch_links", [False, True])
async def test_update_by_the_id_of_a_link_is_one_step(shop, fetch_links):
    oslo, _, commands = shop
    await Order.find(
        Order.customer.id == oslo.id, fetch_links=fetch_links
    ).update({"$set": {"status": "sent"}})
    assert commands.names() == ["update"]
    assert await statuses() == [("Bergen", "new"), ("Oslo", "sent")]


@pytest.mark.parametrize("fetch_links", [False, True])
async def test_find_one_update_by_the_id_of_a_link_is_one_step(
    shop, fetch_links
):
    oslo, _, commands = shop
    await Order.find_one(
        Order.customer.id == oslo.id, fetch_links=fetch_links
    ).update({"$set": {"status": "sent"}})
    assert commands.names() == ["update"]
    assert await statuses() == [("Bergen", "new"), ("Oslo", "sent")]


@pytest.mark.parametrize("fetch_links", [False, True])
async def test_delete_by_the_id_of_a_link_is_one_step(shop, fetch_links):
    oslo, _, commands = shop
    await Order.find(
        Order.customer.id == oslo.id, fetch_links=fetch_links
    ).delete()
    assert commands.names() == ["delete"]
    assert await statuses() == [("Bergen", "new")]


async def test_the_id_of_a_link_with_fetch_links_goes_into_a_bulk_writer(
    shop,
):
    oslo, _, _ = shop
    async with BulkWriter() as bulk:
        await Order.find(
            Order.customer.id == oslo.id, fetch_links=True
        ).update({"$set": {"status": "sent"}}, bulk_writer=bulk)
    assert await statuses() == [("Bergen", "new"), ("Oslo", "sent")]


async def test_a_field_of_the_linked_document_still_needs_two_steps(shop):
    _, _, commands = shop
    await Order.find(Order.customer.city == "Oslo", fetch_links=True).update(
        {"$set": {"status": "sent"}}
    )
    assert commands.names() == ["aggregate", "update"]
    async with BulkWriter() as bulk:
        with pytest.raises(QueryError, match="two steps"):
            Order.find(Order.customer.city == "Oslo", fetch_links=True).update(
                {"$set": {"status": "sent"}}, bulk_writer=bulk
            )


async def test_the_ids_are_read_fresh_not_from_the_query_cache(shop):
    condition = Order.customer.city == "Oslo"
    first = await Order.find(condition, fetch_links=True).to_list()
    assert len(first) == 1
    oslo = await Customer.find_one(Customer.city == "Oslo")
    # a row that the cache does not know: written under the model
    collection = Order.get_pymongo_collection()
    await collection.insert_one(
        {"customer": oslo.to_ref(), "status": "new", "revision_id": None}
    )
    await Order.find(condition, fetch_links=True).update(
        {"$set": {"status": "sent"}}
    )
    assert await statuses() == [
        ("Bergen", "new"),
        ("Oslo", "sent"),
        ("Oslo", "sent"),
    ]


async def test_the_read_of_the_ids_takes_only_the_id_on_the_server(shop):
    _, _, commands = shop
    await Order.find(Order.customer.city == "Oslo").update(
        {"$set": {"status": "sent"}}
    )
    name, command = commands.commands[0]
    assert name == "aggregate"
    stages = command["pipeline"]
    assert stages[-2] == {"$project": {"_id": 1}}
    assert "$limit" in stages[-1]


def limits_of_the_first_step(commands: CommandLog) -> list[int]:
    """The `$limit` stages of the aggregates that read the ids, without the
    last stage that every such read has: the cut that makes the server stop
    at the limit of a write."""
    return [
        stage["$limit"]
        for name, command in commands.commands
        if name == "aggregate"
        for stage in command["pipeline"][:-1]
        if "$limit" in stage
    ]


async def test_a_write_of_one_document_reads_one_id_in_the_first_step(pets):
    await Pet.find_one(Pet.owner.name == "ann", fetch_links=True).update(
        Set({Pet.name: "changed"})
    )
    assert limits_of_the_first_step(pets) == [1]


async def test_a_write_of_many_documents_reads_every_id_in_the_first_step(
    pets,
):
    await Pet.find(Pet.owner.name == "ann", fetch_links=True).update(
        Set({Pet.name: "changed"})
    )
    assert limits_of_the_first_step(pets) == []
    assert await Pet.find(Pet.name == "changed").count() == 3


BAD_FILTER = {"$bogus": 1}


@pytest.mark.parametrize("through_links", [False, True])
async def test_the_read_of_the_ids_names_database_and_collection(
    pets, through_links
):
    if through_links:
        write = Pet.find(
            Pet.owner.name == "ann", BAD_FILTER, fetch_links=True
        ).update(Set({Pet.name: "changed"}))
    else:
        write = (
            Pet.find(BAD_FILTER).limit(1).update(Set({Pet.name: "changed"}))
        )
    with pytest.raises(pymongo.errors.PyMongoError) as caught:
        await write
    error = caught.value
    assert isinstance(error, BeanieError)
    assert (error.database, error.collection) == (log.database, "Pet")
    assert str(error) == "operation failed (code 2)"
    assert error.beanie_hint == (
        "The database or the driver refused the call. "
        "The error of the driver is in __cause__."
    )
