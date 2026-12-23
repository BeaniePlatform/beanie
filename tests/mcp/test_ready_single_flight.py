"""Unit test (SEC-AUDIT S3-017): requests of /ready that arrive while a ping
runs share that ping, so the pool is loaded by one ping, not by one per
request."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx2
import pytest

from beanie._probes import Probes

pytestmark = pytest.mark.unit


class SlowDatabase:
    """A ping that takes a moment and counts how often it was asked."""

    def __init__(self) -> None:
        self.pings = 0

    async def ping(self) -> None:
        self.pings += 1
        await asyncio.sleep(0.2)


async def _unreachable(scope: Any, receive: Any, send: Any) -> None:
    await asyncio.sleep(0)
    raise AssertionError("only the probe paths are asked in this test")


async def test_concurrent_ready_requests_share_one_ping() -> None:
    database = SlowDatabase()
    probes = Probes(_unreachable, database.ping, cache_seconds=0)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=probes),
        base_url="http://testserver",
    ) as client:
        answers = await asyncio.gather(
            *(client.get("/ready") for _ in range(25))
        )
    assert [a.status_code for a in answers] == [200] * 25
    assert database.pings == 1
