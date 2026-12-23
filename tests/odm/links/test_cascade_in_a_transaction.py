"""A cascade over links uses the session of the parent (rows L9, L14, L18):
a delete cascade and a list of links written in a transaction join it and
roll back with it. A transaction needs a replica set."""

from contextlib import asynccontextmanager

import pytest

from beanie import Document
from beanie.actions import Insert, Save, before_event
from beanie.fields import DeleteRules, Link, WriteRules
from tests.support.database import init, require_replica_set

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]


class Child(Document):
    n: int

    @before_event(Insert, Save)
    def refuse_negative(self):
        if self.n < 0:
            raise ValueError("negative")


class Parent(Document):
    name: str
    one: Link[Child] | None = None
    many: list[Link[Child]] = []


@pytest.fixture
async def database():
    async with init(Child, Parent) as database:
        await require_replica_set(database.client)
        yield database


@asynccontextmanager
async def transaction(client, abort=False):
    async with (
        client.start_session() as session,
        await session.start_transaction(),
    ):
        try:
            yield session
        finally:
            if abort:
                await session.abort_transaction()


async def loaded_parent() -> Parent:
    children = [await Child(n=i).insert() for i in range(3)]
    parent = await Parent(name="p", one=children[0], many=children).insert()
    loaded = await Parent.get(parent.id, fetch_links=True)
    assert loaded is not None
    return loaded


async def test_a_cascaded_delete_joins_the_transaction(database):
    parent = await loaded_parent()
    async with transaction(database.client, abort=True) as session:
        await parent.delete(
            link_rule=DeleteRules.DELETE_LINKS, session=session
        )
    # The transaction was aborted: neither the parent nor its links went
    assert await Parent.count() == 1
    assert await Child.count() == 3


async def test_a_cascaded_delete_commits_with_the_transaction(database):
    parent = await loaded_parent()
    async with transaction(database.client) as session:
        await parent.delete(
            link_rule=DeleteRules.DELETE_LINKS, session=session
        )
    assert await Parent.count() == 0
    assert await Child.count() == 0


async def test_a_list_link_cascade_inside_a_transaction(database):
    parent = Parent(name="p", many=[Child(n=i) for i in range(8)])
    async with transaction(database.client) as session:
        await parent.insert(link_rule=WriteRules.WRITE, session=session)
    assert await Parent.count() == 1
    assert await Child.count() == 8


async def test_a_list_link_cascade_rolls_back_with_the_transaction(database):
    parent = Parent(name="p", many=[Child(n=i) for i in range(8)])
    async with transaction(database.client, abort=True) as session:
        await parent.insert(link_rule=WriteRules.WRITE, session=session)
    assert await Parent.count() == 0
    assert await Child.count() == 0


async def test_a_failing_item_stops_the_rest_when_a_session_is_given(
    database,
):
    parent = Parent(name="p", many=[Child(n=-1), Child(n=3)])
    async with database.client.start_session() as session:
        with pytest.raises(ValueError):
            await parent.insert(link_rule=WriteRules.WRITE, session=session)
    # One after the other: the item after the broken one is never written
    assert await Child.count() == 0
