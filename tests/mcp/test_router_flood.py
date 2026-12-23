"""Unit tests for MCP router flood limiting, ceilings, and source grouping."""

import asyncio
import logging
from typing import Any, cast

import httpx2
import pytest

import beanie.platform.mcp._router as router_module
from beanie.exceptions._mcp import _FloodedError
from beanie.platform.mcp._router import PrincipalRouter

pytestmark = pytest.mark.unit

PROXY = "ip:10.0.0.5"


class _Principal:
    key = "k"


class _TokenStore:
    def __init__(self, *good: str) -> None:
        self.good = set(good)
        self.looked: list[str] = []

    async def find_token(
        self, secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> _Principal | None:
        self.looked.append(secret)
        return _Principal() if secret in self.good else None


def _router_of(accounts: _TokenStore, **options: Any) -> PrincipalRouter:
    options.setdefault("cache_seconds", 0.01)
    return PrincipalRouter(
        cast(Any, accounts), lambda _principal: None, **options
    )


def _junk(number: int) -> str:
    return f"bmcp_{number:08d}-random"


async def _flood(
    router: PrincipalRouter, source: str, count: int, start: int = 0
) -> int:
    flooded = 0
    for number in range(start, start + count):
        try:
            await router._principal(_junk(number), source)
        except _FloodedError:
            flooded += 1
    return flooded


async def test_flood_of_random_tokens_does_not_block_known_client() -> None:
    accounts = _TokenStore("good-token")
    router = _router_of(accounts)
    assert await router._principal("good-token", PROXY) is not None
    await _flood(router, PROXY, 40)
    await asyncio.sleep(0.03)
    assert await router._principal("good-token", PROXY) is not None


async def test_known_token_stays_served_above_source_ceiling() -> None:
    accounts = _TokenStore("good-token")
    router = _router_of(accounts, max_failed_per_source=5)
    assert await router._principal("good-token", PROXY) is not None
    assert await _flood(router, PROXY, 10) == 5
    await asyncio.sleep(0.03)
    assert await router._principal("good-token", PROXY) is not None


async def test_unknown_token_over_ceiling_raises_flooded_without_lookup() -> (
    None
):
    accounts = _TokenStore("good-token")
    router = _router_of(accounts, max_failed_per_source=5)
    assert await _flood(router, PROXY, 10) == 5
    assert len(accounts.looked) == 5
    with pytest.raises(_FloodedError) as caught:
        await router._principal("good-token", PROXY)
    assert caught.value.retry_after >= 1
    assert "good-token" not in accounts.looked


async def test_revoked_token_counts_as_unknown_after_cache_expires() -> None:
    accounts = _TokenStore("old-token")
    router = _router_of(
        accounts, max_failed_per_source=2, max_failed_lookups=99
    )
    assert await router._principal("old-token", PROXY) is not None
    accounts.good.clear()
    await asyncio.sleep(0.03)
    assert await router._principal("old-token", PROXY) is None
    await asyncio.sleep(0.03)
    assert await router._principal("old-token", PROXY) is None
    await asyncio.sleep(0.03)
    with pytest.raises(_FloodedError):
        await router._principal("old-token", PROXY)


async def test_known_token_costs_one_lookup_per_cache_window() -> None:
    accounts = _TokenStore("good-token")
    router = _router_of(accounts, cache_seconds=0.2)
    for _ in range(25):
        await router._principal("good-token", PROXY)
    assert accounts.looked.count("good-token") == 1


async def test_single_token_prefix_is_rate_limited_independently() -> None:
    accounts = _TokenStore("good-token")
    router = _router_of(
        accounts,
        cache_seconds=0,
        max_failed_lookups=3,
        max_failed_per_source=100,
    )
    same = [f"bmcp_abcdefgh-{n}" for n in range(6)]
    seen = 0
    for secret in same:
        try:
            await router._principal(secret, PROXY)
        except _FloodedError:
            seen += 1
    assert seen == 3
    assert await router._principal("good-token", PROXY) is not None


async def test_total_ceiling_caps_unknown_lookups_across_all_sources() -> None:
    accounts = _TokenStore("good-token")
    router = _router_of(
        accounts, max_failed_per_source=100, max_failed_total=4
    )
    flooded = 0
    for source, start in (
        ("ip:1.1.1.1", 0),
        ("ip:2.2.2.2", 10),
        ("ip:3.3.3.3", 20),
    ):
        flooded += await _flood(router, source, 2, start)
    assert flooded == 2
    assert len(accounts.looked) == 4


async def test_total_ceiling_does_not_block_known_token() -> None:
    accounts = _TokenStore("good-token")
    router = _router_of(
        accounts, max_failed_per_source=100, max_failed_total=3
    )
    assert await router._principal("good-token", "ip:7.7.7.7") is not None
    await _flood(router, "ip:1.1.1.1", 6)
    await asyncio.sleep(0.03)
    assert await router._principal("good-token", "ip:2.2.2.2") is not None


def test_default_flood_limit_constants() -> None:
    assert router_module.MAX_FAILED_LOOKUPS == 30
    assert router_module.MAX_FAILED_PER_SOURCE == 300
    assert router_module.MAX_FAILED_TOTAL == 3000
    assert pytest.approx(10.0) == router_module.FAILED_WINDOW


async def test_warning_logged_once_when_all_clients_share_one_address(
    caplog: pytest.LogCaptureFixture,
) -> None:
    accounts = _TokenStore(*(f"t{n}" for n in range(6)))
    router = _router_of(accounts)
    with caplog.at_level(logging.WARNING, logger="beanie.platform.mcp"):
        for number in range(6):
            await router._principal(f"t{number}", PROXY)
    warned = [r for r in caplog.records if "same address" in r.getMessage()]
    assert len(warned) == 1
    text = warned[0].getMessage()
    assert "10.0.0.5" in text
    assert "--forwarded-allow-ips" in text


async def test_no_warning_when_clients_use_multiple_addresses(
    caplog: pytest.LogCaptureFixture,
) -> None:
    accounts = _TokenStore(*(f"t{n}" for n in range(8)))
    router = _router_of(accounts)
    with caplog.at_level(logging.WARNING, logger="beanie.platform.mcp"):
        for number in range(8):
            await router._principal(f"t{number}", f"ip:10.0.0.{number % 2}")
    assert not [r for r in caplog.records if "same address" in r.getMessage()]


async def test_trusted_source_bypasses_total_ceiling_for_new_tokens() -> None:
    accounts = _TokenStore("good-a", "good-b")
    router = _router_of(accounts, max_failed_total=20)
    assert await router._principal("good-a", "ip:203.0.113.1") is not None
    for number in range(20):
        await _flood(router, f"ip:198.51.100.{number}", 1, start=number)
    assert await router._principal("good-b", "ip:203.0.113.1") is not None
    with pytest.raises(_FloodedError):
        await router._principal(_junk(999), "ip:192.0.2.77")


async def test_trusted_source_is_still_subject_to_source_ceiling() -> None:
    accounts = _TokenStore("good-a")
    router = _router_of(accounts, max_failed_per_source=5)
    assert await router._principal("good-a", PROXY) is not None
    assert await _flood(router, PROXY, 10) == 5


@pytest.mark.parametrize(
    "one, other",
    [
        ("::ffff:10.0.0.5", "10.0.0.5"),
        ("2001:db8:1:2::1", "2001:db8:1:2:ffff:ffff:ffff:ffff"),
    ],
)
def test_addresses_in_same_network_map_to_one_source(
    one: str, other: str
) -> None:
    router = _router_of(_TokenStore(), max_failed_per_source=5)
    assert router._source({"client": (one, 1)}, "t") == router._source(
        {"client": (other, 1)}, "t"
    )


def test_different_networks_map_to_distinct_sources() -> None:
    router = _router_of(_TokenStore())
    sources = {
        router._source({"client": (host, 1)}, "t")
        for host in (
            "10.0.0.5",
            "10.0.0.6",
            "2001:db8:1:2::1",
            "2001:db8:1:3::1",
        )
    }
    assert len(sources) == 4


def test_flood_error_message_includes_wait_time_and_hint() -> None:
    error = _FloodedError(5)
    assert error.retry_after == 5
    assert str(error) != "5"
    assert "5 seconds" in str(error)
    assert "unknown tokens" in str(error)
    hint = error.beanie_hint
    assert hint
    assert hint[0].isupper()
    assert hint.endswith(".")


async def test_retry_after_uses_oldest_failure_and_recovers_after_window() -> (
    None
):
    accounts = _TokenStore("good-token")
    router = _router_of(
        accounts,
        cache_seconds=0,
        max_failed_per_source=2,
        max_failed_lookups=99,
        failed_window=2.2,
    )
    assert await router._principal(_junk(0), PROXY) is None
    await asyncio.sleep(1.3)
    assert await router._principal(_junk(1), PROXY) is None
    with pytest.raises(_FloodedError) as caught:
        await router._principal(_junk(2), PROXY)
    assert caught.value.retry_after == 1

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(
            app=router, raise_app_exceptions=False, client=("10.0.0.5", 1)
        ),
        base_url="http://test",
    ) as client:
        refused = await client.post(
            "/mcp", headers={"Authorization": "Bearer good-token"}
        )
    assert refused.status_code == 429
    assert refused.text == "too many requests"
    assert refused.headers["retry-after"] == "1"

    await asyncio.sleep(1.0)
    assert await router._principal("good-token", PROXY) is not None
    assert "good-token" in accounts.looked


async def test_failed_prefix_and_total_ceilings_recover_after_window() -> None:
    accounts = _TokenStore()
    router = _router_of(
        accounts,
        cache_seconds=0,
        max_failed_lookups=2,
        max_failed_per_source=100,
        max_failed_total=100,
        failed_window=0.2,
    )
    assert await router._principal("bmcp_abcdefgh-0", PROXY) is None
    assert await router._principal("bmcp_abcdefgh-1", PROXY) is None
    with pytest.raises(_FloodedError) as caught:
        await router._principal("bmcp_abcdefgh-2", PROXY)
    assert caught.value.retry_after >= 1
    assert await router._principal("bmcp_ijklmnop-0", PROXY) is None
    await asyncio.sleep(0.25)
    assert await router._principal("bmcp_abcdefgh-3", PROXY) is None
    assert "bmcp_abcdefgh-3" in accounts.looked

    total_accounts = _TokenStore()
    total_router = _router_of(
        total_accounts,
        cache_seconds=0,
        max_failed_lookups=100,
        max_failed_per_source=100,
        max_failed_total=2,
        failed_window=0.2,
    )
    assert await total_router._principal(_junk(0), "ip:1.1.1.1") is None
    assert await total_router._principal(_junk(1), "ip:2.2.2.2") is None
    with pytest.raises(_FloodedError) as total_caught:
        await total_router._principal(_junk(2), "ip:3.3.3.3")
    assert total_caught.value.retry_after >= 1
    await asyncio.sleep(0.25)
    assert await total_router._principal(_junk(3), "ip:3.3.3.3") is None
    assert _junk(3) in total_accounts.looked


async def test_retry_after_takes_maximum_wait_across_ceilings() -> None:
    router = _router_of(
        _TokenStore(),
        cache_seconds=0,
        max_failed_lookups=2,
        max_failed_per_source=3,
        max_failed_total=100,
        failed_window=2.2,
    )
    assert await router._principal("bmcp_aaaaaaaa-0", PROXY) is None
    await asyncio.sleep(1.3)
    assert await router._principal("bmcp_bbbbbbbb-0", PROXY) is None
    assert await router._principal("bmcp_bbbbbbbb-1", PROXY) is None
    with pytest.raises(_FloodedError) as caught:
        await router._principal("bmcp_bbbbbbbb-2", PROXY)
    assert caught.value.retry_after == 3
