"""Contract tests for transactions, session propagation, and idempotent repeats.

Covers:
- Session propagation (docs/odm/transactions.md, T1-T3): document/query writes
  and reads with `session`, calls without `session` staying outside the
  transaction, `FindMany.set_session()` immutability, and `BulkWriter(session=...)`.
- Multi-collection transaction commit and rollback on replica sets.
- Standalone server transaction refusal (`OperationFailure`).
- Idempotent vs non-idempotent repeat behavior (docs/odm/atomicity.md, A49-A51).
"""

from typing import Annotated

import pytest
from pydantic import Field
from pymongo.errors import DuplicateKeyError, OperationFailure

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import BeanieError, NotSupportedError
from beanie.fields import Indexed, PydanticObjectId
from beanie.operators import Inc, Push, Set
from tests.support.database import (
    init,
    is_replica_set_reply,
    require_replica_set,
)

pytestmark = pytest.mark.contract


class Account(Document):
    owner: Annotated[str, Indexed(unique=True)]
    balance: int = 0
    events: list[str] = Field(default_factory=list)

    class Settings:
        use_state_management = True


class TransferLog(Document):
    memo: str
    amount: int


class CounterRecord(Document):
    label: str
    value: int = 0
    tags: list[str] = Field(default_factory=list)

    class Settings:
        use_state_management = True


def _assert_duplicate_key_error(error: DuplicateKeyError) -> None:
    assert isinstance(error, BeanieError)
    assert str(error) == "duplicate key (code 11000)"
    assert error.beanie_hint == (
        "The database or the driver refused the call. "
        "The error of the driver is in __cause__."
    )


@pytest.mark.replica_set
async def test_session_propagates_across_document_and_query_reads_and_writes() -> (
    None
):
    async with init(Account, TransferLog) as env:
        await require_replica_set(env.client)
        alice = await Account(owner="alice", balance=100).insert()

        async with (
            env.client.start_session() as session,
            await session.start_transaction(),
        ):
            await alice.inc({Account.balance: -25}, session=session)
            await TransferLog(memo="payout", amount=25).insert(session=session)

            # Reads with the same session see uncommitted writes.
            inside_get = await Account.get(alice.id, session=session)
            assert inside_get is not None
            assert inside_get.balance == 75
            inside_find = await TransferLog.find_one(
                TransferLog.memo == "payout", session=session
            )
            assert inside_find is not None
            inside_agg = await TransferLog.aggregate(
                [{"$count": "total"}], session=session
            ).to_list()
            assert inside_agg == [{"total": 1}]

            # Reads without the session do not see uncommitted writes.
            outside_get = await Account.get(alice.id)
            assert outside_get is not None
            assert outside_get.balance == 100
            assert await TransferLog.count() == 0

        # After commit, both collections reflect the transaction.
        committed = await Account.get(alice.id)
        assert committed is not None
        assert committed.balance == 75
        assert await TransferLog.count() == 1


@pytest.mark.replica_set
async def test_call_without_session_is_not_part_of_open_transaction() -> None:
    async with init(Account, TransferLog) as env:
        await require_replica_set(env.client)
        async with env.client.start_session() as session:
            await session.start_transaction()
            await Account(owner="inside", balance=10).insert(session=session)
            await TransferLog(memo="outside", amount=1).insert()
            await session.abort_transaction()

        assert await Account.find_one(Account.owner == "inside") is None
        outside = await TransferLog.find_one(TransferLog.memo == "outside")
        assert outside is not None
        assert outside.amount == 1


@pytest.mark.replica_set
async def test_set_session_returns_new_query_and_clears_with_none() -> None:
    async with init(Account) as env:
        await require_replica_set(env.client)
        base = Account.find(Account.owner == "bob")
        assert base.session is None

        async with env.client.start_session() as session:
            await session.start_transaction()
            await Account(owner="bob", balance=50).insert(session=session)

            bound = base.set_session(session)
            cleared = bound.set_session(None)
            assert base.session is None
            assert bound.session is session
            assert cleared.session is None

            assert len(await bound.to_list()) == 1
            assert len(await cleared.to_list()) == 0
            await session.abort_transaction()


@pytest.mark.replica_set
async def test_bulk_writer_session_joins_transaction_and_refuses_per_call_session() -> (
    None
):
    async with init(Account, TransferLog) as env:
        await require_replica_set(env.client)
        async with env.client.start_session() as session:
            writer = BulkWriter(session=session)
            with pytest.raises(
                NotSupportedError, match=r"BulkWriter\(session="
            ) as caught:
                await Account.insert_one(
                    Account(owner="conflict"),
                    session=session,
                    bulk_writer=writer,
                )
            assert caught.value.beanie_hint is not None
            assert "BulkWriter(session=session)" in caught.value.beanie_hint

            await session.start_transaction()
            await Account.insert_one(
                Account(owner="queued", balance=5), bulk_writer=writer
            )
            await TransferLog.insert_one(
                TransferLog(memo="queued", amount=5), bulk_writer=writer
            )
            await writer.commit()
            assert (
                await Account.find_one(
                    Account.owner == "queued", session=session
                )
                is not None
            )
            assert await Account.count() == 0
            await session.abort_transaction()

        assert await Account.count() == 0
        assert await TransferLog.count() == 0


@pytest.mark.replica_set
async def test_multi_collection_transaction_rolls_back_on_error() -> None:
    async with init(Account, TransferLog) as env:
        await require_replica_set(env.client)
        await Account(owner="existing", balance=10).insert()

        async def _write_then_duplicate() -> None:
            async with (
                env.client.start_session() as session,
                await session.start_transaction(),
            ):
                await TransferLog(memo="step_one", amount=10).insert(
                    session=session
                )
                await Account(owner="existing", balance=99).insert(
                    session=session
                )

        with pytest.raises(DuplicateKeyError) as caught:
            await _write_then_duplicate()
        _assert_duplicate_key_error(caught.value)

        assert await TransferLog.count() == 0
        stored = await Account.find_one(Account.owner == "existing")
        assert stored is not None
        assert stored.balance == 10


@pytest.mark.standalone
async def test_standalone_server_refuses_transaction_with_operation_failure() -> (
    None
):
    async with init(TransferLog) as env:
        hello = await env.client.admin.command("hello")
        if is_replica_set_reply(hello) or hello.get("msg") == "isdbgrid":
            pytest.skip(
                "test requires a standalone server without replica set"
            )

        async def _insert_in_transaction() -> None:
            async with (
                env.client.start_session() as session,
                await session.start_transaction(),
            ):
                await TransferLog(memo="standalone", amount=1).insert(
                    session=session
                )

        with pytest.raises(OperationFailure) as caught:
            await _insert_in_transaction()
        error = caught.value
        assert isinstance(error, BeanieError)
        assert str(error) == "operation failed (code 20)"
        assert error.beanie_hint == (
            "The database or the driver refused the call. "
            "The error of the driver is in __cause__."
        )
        assert "Transaction numbers are only allowed on a replica set" in str(
            error.__cause__
        )

        assert await TransferLog.count() == 0


async def test_idempotent_calls_produce_the_same_state_when_repeated() -> None:
    async with init(CounterRecord):
        record = await CounterRecord(label="idem", value=1).insert()

        # Repeated Set update gives the same value.
        for _ in range(3):
            await CounterRecord.find_one(CounterRecord.label == "idem").update(
                Set({CounterRecord.value: 10})
            )
        loaded = await CounterRecord.get(record.id)
        assert loaded is not None
        assert loaded.value == 10

        # Repeated replace, save, and save_changes give the same state.
        loaded.value = 20
        for _ in range(2):
            await loaded.replace()
        for _ in range(2):
            await loaded.save()
        loaded.value = 25
        for _ in range(2):
            await loaded.save_changes()
        stored = await CounterRecord.get(record.id)
        assert stored is not None
        assert stored.value == 25

        # Repeated delete deletes once and reports 0 deleted on repeat.
        first_delete = await stored.delete()
        second_delete = await stored.delete()
        assert first_delete is not None
        assert second_delete is not None
        assert first_delete.deleted_count == 1
        assert second_delete.deleted_count == 0


async def test_non_idempotent_calls_accumulate_or_duplicate_when_repeated() -> (
    None
):
    async with init(CounterRecord):
        record = await CounterRecord(label="repeat", value=0).insert()

        for _ in range(3):
            await CounterRecord.find_one(
                CounterRecord.label == "repeat"
            ).update(Inc({CounterRecord.value: 2}))
            await CounterRecord.find_one(
                CounterRecord.label == "repeat"
            ).update(Push({CounterRecord.tags: "tick"}))

        stored = await CounterRecord.get(record.id)
        assert stored is not None
        assert stored.value == 6
        assert stored.tags == ["tick", "tick", "tick"]

        # Inserting a document with no explicit id twice writes two rows.
        await CounterRecord(label="dup_no_id").insert()
        await CounterRecord(label="dup_no_id").insert()
        assert (
            await CounterRecord.find(
                CounterRecord.label == "dup_no_id"
            ).count()
            == 2
        )


async def test_explicit_id_makes_repeated_insert_raise_duplicate_key_error() -> (
    None
):
    async with init(CounterRecord):
        chosen_id = PydanticObjectId()
        await CounterRecord(id=chosen_id, label="once").insert()
        with pytest.raises(DuplicateKeyError) as caught:
            await CounterRecord(id=chosen_id, label="once").insert()
        _assert_duplicate_key_error(caught.value)
        assert (
            await CounterRecord.find(CounterRecord.label == "once").count()
            == 1
        )
