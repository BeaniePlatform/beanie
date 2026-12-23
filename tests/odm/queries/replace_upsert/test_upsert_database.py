"""`upsert(..., on_insert=doc)` forwards the database remembered by the query to
its insert branch, so awaiting the query outside the `use_database` block still
inserts into the query's database."""

import pytest

from beanie import Document
from beanie.bulk import WriterResult
from beanie.database import Database, add_database
from beanie.exceptions import DatabaseMismatchError
from beanie.operators import Set
from tests.support.database import (
    init_on,
    scratch_database,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Account(Document):
    code: str
    balance: int


@pytest.fixture
async def two_databases():
    async with scratch_database("upsert_first") as first:
        client = first.client
        second = client[unique_database_name("upsert_second")]
        await init_on(first, Account)
        await add_database(second, document_models=[Account])
        try:
            yield first, second
        finally:
            await client.drop_database(second.name)


async def test_find_one_upsert_on_insert_writes_to_remembered_database(
    two_databases,
):
    _, second = two_databases
    doc = Account(code="a1", balance=10)
    with Database(second):
        query = Account.find_one(Account.code == "a1").upsert(
            Set({Account.balance: 20}),
            on_insert=doc,
        )

    result = await query

    assert isinstance(result, WriterResult)
    assert result.upserted_id == doc.id
    assert doc.is_same_database(query)
    assert await Account.find_all().count() == 0
    with Database(second):
        found = await Account.find_one(Account.code == "a1")
        assert found is not None
        assert found.balance == 10


async def test_find_many_upsert_on_insert_writes_to_remembered_database_in_other_block(
    two_databases,
):
    first, second = two_databases
    doc = Account(code="b1", balance=5)
    with Database(second):
        query = Account.find(Account.code == "b1").upsert(
            Set({Account.balance: 50}),
            on_insert=doc,
        )

    with Database(first):
        result = await query

    assert isinstance(result, WriterResult)
    assert result.upserted_id == doc.id
    assert doc.is_same_database(query)
    assert await Account.find_all().count() == 0
    with Database(second):
        found = await Account.find_one(Account.code == "b1")
        assert found is not None
        assert found.balance == 5


async def test_upsert_on_insert_refuses_document_bound_to_other_database(
    two_databases,
):
    first, second = two_databases
    existing = await Account(code="c1", balance=1).insert()

    with Database(second):
        query = Account.find_one(Account.code == "c1").upsert(
            Set({Account.balance: 2}),
            on_insert=existing,
        )

    with pytest.raises(DatabaseMismatchError) as caught:
        await query

    message = str(caught.value)
    assert "Account" in message
    assert first.name in message
    assert second.name in message
    assert caught.value.beanie_hint
