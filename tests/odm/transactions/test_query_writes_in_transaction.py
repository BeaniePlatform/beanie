"""A write of a find query runs in the session it was given.

The query keeps no session of its own after the write step, so the session
reaches the driver call through the arguments. A write in an aborted
transaction leaves the stored document unchanged, is not visible outside before
commit, and persists when committed.
"""

from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from pymongo.asynchronous.client_session import AsyncClientSession

from beanie import Document
from beanie.operators import Set
from beanie.testing import ThrowawayDatabase
from tests.support.database import init, require_replica_set

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]


class LedgerEntry(Document):
    rank: int
    tag: str = "initial"


WRITES: dict[str, Callable[[AsyncClientSession], Any]] = {
    "replace_one": lambda s: LedgerEntry.find_one(
        LedgerEntry.rank == 1
    ).replace_one(LedgerEntry(rank=1, tag="replaced"), session=s),
    "find_one_update": lambda s: LedgerEntry.find_one(
        LedgerEntry.rank == 1
    ).update(Set({LedgerEntry.tag: "changed"}), session=s),
    "find_one_delete": lambda s: LedgerEntry.find_one(
        LedgerEntry.rank == 1
    ).delete(session=s),
    "find_many_update": lambda s: LedgerEntry.find(
        LedgerEntry.rank == 1
    ).update(Set({LedgerEntry.tag: "changed"}), session=s),
    "find_many_delete": lambda s: LedgerEntry.find(
        LedgerEntry.rank == 1
    ).delete(session=s),
}


@pytest.fixture
async def ledger_env() -> AsyncIterator[ThrowawayDatabase]:
    async with init(LedgerEntry) as env:
        await require_replica_set(env.client)
        await LedgerEntry(rank=1).insert()
        yield env


@pytest.mark.parametrize("name", sorted(WRITES))
async def test_an_aborted_transaction_leaves_the_stored_document_as_it_was(
    name: str, ledger_env: ThrowawayDatabase
) -> None:
    async with ledger_env.client.start_session() as session:
        await session.start_transaction()
        await WRITES[name](session)
        await session.abort_transaction()
    stored = await LedgerEntry.find_one(LedgerEntry.rank == 1)
    assert stored is not None
    assert stored.tag == "initial"


@pytest.mark.parametrize("name", sorted(WRITES))
async def test_a_write_in_a_transaction_is_not_seen_outside_before_commit(
    name: str, ledger_env: ThrowawayDatabase
) -> None:
    async with ledger_env.client.start_session() as session:
        await session.start_transaction()
        await WRITES[name](session)
        outside = await LedgerEntry.find_one(LedgerEntry.rank == 1)
        await session.abort_transaction()
    assert outside is not None
    assert outside.tag == "initial"


@pytest.mark.parametrize("name", sorted(WRITES))
async def test_a_committed_transaction_persists_the_query_write(
    name: str, ledger_env: ThrowawayDatabase
) -> None:
    async with (
        ledger_env.client.start_session() as session,
        await session.start_transaction(),
    ):
        await WRITES[name](session)
    stored = await LedgerEntry.find_one(LedgerEntry.rank == 1)
    if "delete" in name:
        assert stored is None
    elif name == "replace_one":
        assert stored is not None
        assert stored.tag == "replaced"
    else:
        assert stored is not None
        assert stored.tag == "changed"
