"""Contract tests for refused operations on `BulkWriter`: unknown driver
keywords (`QueryError` with hint), `upsert(on_insert=...)`, queued
`response_type` / `projection` / non-mapping `sort` (`UpdateError` with hint),
and two-step query writes (`sort`/`skip`/`limit` or linked-field filters
raising `QueryError` with hint)."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    BeanieError,
    NotSupportedError,
    QueryError,
    UpdateError,
)
from beanie.fields import Link
from beanie.queries import UpdateResponse
from tests.support.bulk_writer import configure_send_way
from tests.support.database import init

pytestmark = pytest.mark.contract


class Account(Document):
    owner: str
    balance: int = 0


class Invoice(Document):
    reference: str
    account: Link[Account] | None = None


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_unknown_driver_keyword_with_bulk_writer_is_refused(
    way: str,
) -> None:
    async with init(Account) as env:
        await configure_send_way(env.client, way, Account)
        await Account(owner="alice", balance=1).insert()
        writer = BulkWriter()
        with pytest.raises(QueryError) as caught:
            await Account.find_one(Account.owner == "alice").update(
                {"$set": {"owner": "bob"}}, bulk_writer=writer, bogus=1
            )
        assert "bogus" in str(caught.value)
        assert "'bogus'" in caught.value.beanie_hint
        assert writer.operations == []
        assert await Account.find_one(Account.owner == "alice") is not None


async def test_update_one_response_type_refused_on_writer_for_each_member() -> (
    None
):
    async with init(Account):
        await Account(owner="alice", balance=1).insert()
        for response_type in UpdateResponse:
            async with BulkWriter() as writer:
                with pytest.raises(UpdateError) as caught:
                    await Account.find_one(Account.owner == "alice").update(
                        {"$set": {"balance": 6}},
                        bulk_writer=writer,
                        response_type=response_type,
                    )
                assert isinstance(caught.value, BeanieError)
                assert "response_type" in str(caught.value)
                assert "bulk writer" in str(caught.value)
                assert "response_type" in caught.value.beanie_hint
                assert "bulk_writer" in caught.value.beanie_hint
                assert writer.operations == []
        assert await Account.find_all().count() == 1
        row = await Account.find_one(Account.owner == "alice")
        assert row is not None
        assert row.balance == 1


async def test_update_one_projection_and_list_sort_refused_on_writer() -> None:
    async with init(Account):
        await Account(owner="alice", balance=1).insert()
        async with BulkWriter() as writer:
            with pytest.raises(UpdateError) as caught:
                await Account.find_one(Account.owner == "alice").update(
                    {"$set": {"balance": 6}},
                    bulk_writer=writer,
                    projection={"owner": 1},
                )
            assert "projection" in str(caught.value)
            assert "bulk writer" in str(caught.value)
            assert "projection" in caught.value.beanie_hint
            assert "bulk_writer" in caught.value.beanie_hint
            assert writer.operations == []

            with pytest.raises(UpdateError) as caught:
                await Account.find_one(Account.owner == "alice").update(
                    {"$set": {"balance": 6}},
                    bulk_writer=writer,
                    sort=[("owner", 1)],
                )
            assert "sort" in str(caught.value)
            assert "mapping" in str(caught.value)
            assert "sort=" in caught.value.beanie_hint
            assert "bulk_writer" in caught.value.beanie_hint
            assert writer.operations == []

        row = await Account.find_one(Account.owner == "alice")
        assert row is not None
        assert row.balance == 1


async def test_update_one_upsert_with_on_insert_refused_on_writer() -> None:
    async with init(Account):
        await Account(owner="alice", balance=1).insert()
        async with BulkWriter() as writer:
            query = Account.find_one(Account.owner == "alice").upsert(
                {"$set": {"balance": 5}},
                on_insert=Account(owner="alice", balance=9),
            )
            query = query.update({"$set": {"balance": 6}}, bulk_writer=writer)
            with pytest.raises(UpdateError) as caught:
                await query
            assert isinstance(caught.value, BeanieError)
            assert "on_insert" in str(caught.value)
            assert "bulk_writer" in caught.value.beanie_hint
            assert writer.operations == []
        assert await Account.find_all().count() == 1
        row = await Account.find_one(Account.owner == "alice")
        assert row is not None
        assert row.balance == 1


async def test_update_many_upsert_with_on_insert_refused_on_writer() -> None:
    async with init(Account):
        await Account(owner="alice", balance=1).insert()
        async with BulkWriter() as writer:
            query = Account.find(Account.owner == "missing").upsert(
                {"$set": {"balance": 5}},
                on_insert=Account(owner="missing"),
            )
            query = query.update({"$set": {"balance": 6}}, bulk_writer=writer)
            with pytest.raises(UpdateError) as caught:
                await query
            assert "on_insert" in str(caught.value)
            assert "bulk_writer" in caught.value.beanie_hint
            assert writer.operations == []
        assert await Account.find_all().count() == 1


async def test_two_step_query_writes_refuse_bulk_writer() -> None:
    async with init(Account, Invoice):
        account = await Account(owner="alice", balance=10).insert()
        invoice = await Invoice(reference="inv-1", account=account).insert()

        writer = BulkWriter()
        with pytest.raises(QueryError, match="two steps") as caught:
            await (
                Account.find(Account.balance > 0)
                .sort(Account.owner)
                .limit(1)
                .update({"$set": {"balance": 0}}, bulk_writer=writer)
            )
        assert "bulk_writer" in caught.value.beanie_hint
        assert writer.operations == []

        with pytest.raises(QueryError, match="two steps") as caught:
            await (
                Account.find(Account.balance > 0)
                .sort(Account.owner)
                .limit(1)
                .delete(bulk_writer=writer)
            )
        assert "bulk_writer" in caught.value.beanie_hint
        assert writer.operations == []

        with pytest.raises(QueryError, match="two steps") as caught:
            await (
                Account.find(Account.balance > 0)
                .skip(1)
                .update({"$set": {"balance": 0}}, bulk_writer=writer)
            )
        assert "bulk_writer" in caught.value.beanie_hint
        assert writer.operations == []

        with pytest.raises(QueryError, match="two steps") as caught:
            await (
                Account.find(Account.balance > 0)
                .skip(1)
                .delete(bulk_writer=writer)
            )
        assert "bulk_writer" in caught.value.beanie_hint
        assert writer.operations == []

        with pytest.raises(QueryError, match="two steps") as caught:
            await Invoice.find(Invoice.account.owner == "alice").update(
                {"$set": {"reference": "changed"}}, bulk_writer=writer
            )
        assert "bulk_writer" in caught.value.beanie_hint
        assert writer.operations == []

        with pytest.raises(QueryError, match="two steps") as caught:
            await Invoice.find(Invoice.account.owner == "alice").delete(
                bulk_writer=writer
            )
        assert "bulk_writer" in caught.value.beanie_hint
        assert writer.operations == []

        stored_account = await Account.get(account.id)
        stored_invoice = await Invoice.get(invoice.id)
        assert stored_account is not None
        assert stored_account.balance == 10
        assert stored_invoice is not None
        assert stored_invoice.reference == "inv-1"


async def test_plain_update_with_a_writer_still_queues() -> None:
    async with init(Account):
        await Account(owner="alice", balance=1).insert()
        async with BulkWriter() as writer:
            await Account.find_one(Account.owner == "alice").update(
                {"$set": {"balance": 7}}, bulk_writer=writer
            )
        row = await Account.find_one(Account.owner == "alice")
        assert row is not None
        assert row.balance == 7


async def test_upsert_without_a_writer_still_inserts() -> None:
    async with init(Account):
        await Account(owner="alice", balance=1).insert()
        await Account.find_one(Account.owner == "new").upsert(
            {"$set": {"balance": 1}}, on_insert=Account(owner="new", balance=3)
        )
        assert await Account.find_all().count() == 2


def test_not_supported_error_docstring_uses_valid_unsupported_example() -> (
    None
):
    doc = NotSupportedError.__doc__ or ""
    assert "WriteRules.WRITE" not in doc
    assert "session" in doc
    assert "bulk_writer" in doc
