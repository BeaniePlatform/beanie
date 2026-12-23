"""Unit test (SEC-AUDIT S3-018): the limits of unknown tokens count a lookup
from the moment it starts, so a burst of concurrent made-up tokens cannot all
pass the check before the first one has finished."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest

from beanie.exceptions._mcp import _FloodedError
from beanie.platform.mcp._router import PrincipalRouter

pytestmark = pytest.mark.unit

SOURCE = "ip:10.0.0.9"
LIMIT = 5


class SlowTokens:
    """A token store whose lookup takes a moment, so lookups overlap."""

    def __init__(self) -> None:
        self.looked: list[str] = []

    async def find_token(
        self, secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> None:
        self.looked.append(secret)
        await asyncio.sleep(0.05)


async def _try(router: PrincipalRouter, number: int) -> bool:
    try:
        await router._principal(f"bmcp_{number:08d}-random", SOURCE)
    except _FloodedError:
        return True
    return False


async def test_a_burst_of_made_up_tokens_is_stopped_at_the_source_limit() -> (
    None
):
    tokens = SlowTokens()
    router = PrincipalRouter(
        cast(Any, tokens),
        lambda _principal: None,
        max_failed_per_source=LIMIT,
        max_failed_lookups=1000,
        max_failed_total=1000,
    )
    refused = await asyncio.gather(*(_try(router, n) for n in range(100)))
    assert len(tokens.looked) <= LIMIT
    assert sum(refused) >= 100 - LIMIT


class ValidTokens:
    """A store that knows every token it is asked for."""

    async def find_token(
        self, secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> object:
        await asyncio.sleep(0.01)
        return object()


async def test_lookups_that_found_a_token_leave_nothing_counted() -> None:
    router = PrincipalRouter(
        cast(Any, ValidTokens()),
        lambda _principal: None,
        max_failed_per_source=LIMIT,
        max_failed_lookups=LIMIT,
        max_failed_total=LIMIT,
    )
    for number in range(4 * LIMIT):
        assert await router._principal(f"bmcp_{number:08d}-ok", SOURCE)
