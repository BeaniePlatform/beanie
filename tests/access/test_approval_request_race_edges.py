"""Ten clients ask at once for a person while another person already waits:
every answer is the request of the person asked for, never the one that waits.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from contextlib import AsyncExitStack
from typing import Any

import pytest
from pymongo import AsyncMongoClient

from beanie.platform.access._approvals import Approvals
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.feature

T0 = dt.datetime(2026, 12, 1, 9, 0, tzinfo=dt.UTC)


async def test_ten_asks_for_one_person_never_answer_with_another() -> None:
    name = unique_database_name("acc_appr_edge")
    async with AsyncExitStack() as stack:
        clients: list[AsyncMongoClient[Any]] = [
            await stack.enter_async_context(AsyncMongoClient(server_dsn()))
            for _ in range(10)
        ]
        try:
            await Approvals(clients[0][name]).request(
                "google", "g-a", "a@corp.example", now=T0
            )
            asked = await asyncio.gather(
                *(
                    Approvals(client[name]).request(
                        "google", "g-b", "b@corp.example", now=T0
                    )
                    for client in clients
                )
            )
            assert {item.subject for item in asked} == {"g-b"}
            assert len({item.id for item in asked}) == 1
            waiting = await Approvals(clients[0][name]).waiting(now=T0)
            assert sorted(item.subject for item in waiting) == ["g-a", "g-b"]
        finally:
            await clients[0].drop_database(name)
