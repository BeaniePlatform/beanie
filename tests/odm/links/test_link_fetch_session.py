"""Inside a transaction the fetch methods take the `session`: a read that gets
it sees the uncommitted writes, a read without it happens outside the
transaction and does not. `fetch_many` asks the database once for each class,
not once for each link. A transaction needs a replica set."""

from contextlib import asynccontextmanager

import pytest
from bson import DBRef, ObjectId
from pydantic import Field
from pymongo import monitoring

from beanie import Document
from beanie.fields import BackLink, Link
from tests.support.database import init, require_replica_set

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]


class ReadCounter(monitoring.CommandListener):
    """A real command listener of the driver: the reads that go to the
    database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.reads = 0

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in {
            "find",
            "aggregate",
        }:
            self.reads += 1

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


counter = ReadCounter()
monitoring.register(counter)


class Kid(Document):
    age: int


class Stranger(Document):
    age: int


class Parent(Document):
    name: str
    child: Link[Kid] | None = None
    kids: list[Link[Kid]] = []


class Pet(Document):
    name: str
    owner: Link["Owner"]


class Owner(Document):
    name: str
    pets: list[BackLink[Pet]] = Field(
        json_schema_extra={"original_field": "owner"},
    )


async def counting(*models):
    async with init(*models) as database:
        await require_replica_set(database.client)
        counter.database = database.name
        counter.reads = 0
        yield database


@pytest.fixture
async def database():
    async for database in counting(Kid):
        yield database


@pytest.fixture
async def stranger_database():
    async for database in counting(Kid, Stranger):
        yield database


@pytest.fixture
async def parent_database():
    async for database in counting(Kid, Parent):
        yield database


@pytest.fixture
async def owner_database():
    async for database in counting(Pet, Owner):
        yield database


@asynccontextmanager
async def transaction(database):
    """An open transaction that is aborted when the block ends."""
    async with database.client.start_session() as session:
        await session.start_transaction()
        try:
            yield session
        finally:
            await session.abort_transaction()


def link_to(document):
    return Link(ref=document.to_ref(), document_class=type(document))


async def test_fetch_sees_a_document_of_the_open_transaction(database):
    async with transaction(database) as session:
        kid = await Kid(age=1).insert(session=session)
        link = link_to(kid)
        outside = await link.fetch()
        inside = await link.fetch(session=session)
        assert isinstance(outside, Link)  # not committed: not visible
        assert isinstance(inside, Kid)
        assert inside.age == 1
        assert (await Link.fetch_one(link, session=session)).age == 1


async def test_fetch_one_without_the_session_gives_the_link(database):
    async with transaction(database) as session:
        kid = await Kid(age=1).insert(session=session)
        link = link_to(kid)
        assert await Link.fetch_one(link) is link


async def test_fetch_many_and_fetch_list_take_the_session(database):
    async with transaction(database) as session:
        kids = [await Kid(age=i).insert(session=session) for i in range(3)]
        links = [link_to(kid) for kid in kids]
        many = await Link.fetch_many(links, session=session)
        assert [c.age for c in many] == [0, 1, 2]
        listed = await Link.fetch_list(links, session=session)
        assert [c.age for c in listed] == [0, 1, 2]
        assert all(isinstance(x, Link) for x in await Link.fetch_many(links))
        assert all(isinstance(x, Link) for x in await Link.fetch_list(links))


async def test_fetch_link_and_fetch_all_links_take_the_session(
    parent_database,
):
    async with transaction(parent_database) as session:
        kids = [await Kid(age=i).insert(session=session) for i in range(2)]
        parent = await Parent(name="p", child=kids[0], kids=kids).insert(
            session=session
        )
        loaded = await Parent.get(parent.id, session=session)
        await loaded.fetch_link("child", session=session)
        assert isinstance(loaded.child, Kid)
        loaded = await Parent.get(parent.id, session=session)
        await loaded.fetch_all_links(session=session)
        assert isinstance(loaded.child, Kid)
        assert [k.age for k in loaded.kids] == [0, 1]


async def test_a_back_link_is_read_in_the_session_too(owner_database):
    async with transaction(owner_database) as session:
        owner = await Owner(name="o", pets=[]).insert(session=session)
        await Pet(name="rex", owner=owner).insert(session=session)
        loaded = await Owner.get(owner.id, session=session)
        await loaded.fetch_link("pets", session=session)
        assert [p.name for p in loaded.pets] == ["rex"]


async def test_fetch_many_asks_once_per_class_not_once_per_link(
    stranger_database,
):
    kids = [await Kid(age=i).insert() for i in range(40)]
    strangers = [await Stranger(age=i).insert() for i in range(3)]
    links = [link_to(kid) for kid in kids]
    links.insert(5, link_to(strangers[0]))
    counter.reads = 0
    result = await Link.fetch_many(links)
    assert counter.reads == 2
    assert len(result) == 41
    assert isinstance(result[5], Stranger)
    assert [r.age for r in result[:5]] == [0, 1, 2, 3, 4]
    assert [r.age for r in result[6:9]] == [5, 6, 7]


async def test_fetch_many_keeps_a_link_whose_target_is_gone(database):
    kid = await Kid(age=1).insert()
    gone = await Kid(age=2).insert()
    links = [link_to(kid), link_to(gone)]
    await gone.delete()
    result = await Link.fetch_many(links)
    assert isinstance(result[0], Kid)
    assert isinstance(result[1], Link)


async def test_the_read_joins_the_session(database):
    async with transaction(database) as session:
        kids = [await Kid(age=i).insert(session=session) for i in range(3)]
        links = [link_to(kid) for kid in kids]
        outside = await links[0].fetch()
        assert outside is links[0]
        inside = await links[0].fetch(session=session)
        assert inside.age == 0
        assert (await Link.fetch_one(links[1], session=session)).age == 1
        many = await Link.fetch_many(links, session=session)
        assert [item.age for item in many] == [0, 1, 2]
        listed = await Link.fetch_list(links, session=session)
        assert [item.age for item in listed] == [0, 1, 2]
        assert all(
            isinstance(item, Link) for item in await Link.fetch_many(links)
        )
        outside_list = await Link.fetch_list(links)
        assert all(isinstance(item, Link) for item in outside_list)


async def test_fetch_links_of_the_loaded_document_joins_the_session(
    parent_database,
):
    async with transaction(parent_database) as session:
        kid = await Kid(age=5).insert(session=session)
        parent = await Parent(name="m", child=kid).insert(session=session)
        fetched = await link_to(parent).fetch(
            fetch_links=True, session=session
        )
        assert isinstance(fetched.child, Kid)
        assert fetched.child.age == 5


async def test_a_gone_link_stays_a_link_in_the_session(database):
    async with transaction(database) as session:
        gone = Link(DBRef("Kid", ObjectId()), Kid)
        assert await gone.fetch(session=session) is gone
