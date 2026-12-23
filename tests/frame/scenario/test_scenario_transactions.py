"""Replica-set transaction isolation, abort, and commit scenario for Frame (FC-65)."""

from __future__ import annotations

from typing import Any

import pytest

from beanie import Document, agg
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.scenario


class TxOrder(Document):
    code: str
    amount: int


@pytest.mark.replica_set
async def test_frame_in_replica_set_transaction_isolation_abort_and_commit():
    """FC-65: In-tx Frame(session=s) sees uncommitted writes; abort reverts; commit persists."""
    async with scratch_database("frame_tx") as scratch:
        await init_on(scratch, TxOrder)
        await TxOrder(code="pre", amount=10).insert()

        async def total_sum(session: Any = None) -> int:
            frame = (
                TxOrder.find().frame(session=session)
                if session is not None
                else TxOrder.find().frame()
            )
            return await frame.group_by().agg(total=agg.Sum("amount")).value()

        # 1. Transaction that aborts
        async with (
            scratch.client.start_session() as session,
            await session.start_transaction(),
        ):
            await TxOrder(code="tx_abort", amount=20).insert(session=session)
            assert await total_sum(session=session) == 30
            assert await total_sum() == 10
            await session.abort_transaction()

        assert await total_sum() == 10

        # 2. Transaction that commits
        async with (
            scratch.client.start_session() as session,
            await session.start_transaction(),
        ):
            await TxOrder(code="tx_commit", amount=20).insert(session=session)
            assert await total_sum(session=session) == 30
            assert await total_sum() == 10

        assert await total_sum() == 30
