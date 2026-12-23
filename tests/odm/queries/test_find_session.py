"""The session of a find query (docs/odm/find.md, "Options"): a chained
`find_many(..., session=session)` and `set_session(session)` keep the session,
so the whole chain reads inside the transaction and sees its uncommitted
writes; a chain without the session does not. A transaction needs a replica
set."""

import pytest

from beanie import Document
from tests.support.database import init, require_replica_set

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]


class Entry(Document):
    number: int = 0
    mark: str | None = None


@pytest.fixture
async def database():
    async with init(Entry) as database:
        await require_replica_set(database.client)
        for number in range(5):
            await Entry(
                number=number, mark=None if number > 1 else "x"
            ).insert()
        yield database


@pytest.fixture
async def transaction(database):
    """A transaction with one more row (number 9, no mark) written in it."""
    async with (
        database.client.start_session() as session,
        await session.start_transaction(),
    ):
        await Entry(number=9).insert(session=session)
        yield session


def chain():
    return Entry.find_many(Entry.number > 1).find_many(Entry.mark == None)


async def test_a_chain_without_the_session_does_not_see_the_transaction(
    transaction,
):
    assert [row.number for row in await chain().sort("number").to_list()] == [
        2,
        3,
        4,
    ]


async def test_set_session_makes_the_chain_see_the_transaction(transaction):
    query = chain().set_session(transaction).sort("number")

    assert [row.number for row in await query.to_list()] == [2, 3, 4, 9]


async def test_a_chained_find_many_keeps_the_session_it_is_given(transaction):
    query = (
        Entry.find_many(Entry.number > 1)
        .find_many(Entry.mark == None, session=transaction)
        .sort("number")
    )

    assert [row.number for row in await query.to_list()] == [2, 3, 4, 9]
