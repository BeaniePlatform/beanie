"""Contract tests for MCP router token cache lifetime and revocation without restart."""

import asyncio
import math
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest

from beanie.platform.mcp._router import CACHE_SECONDS, PrincipalRouter

pytestmark = pytest.mark.contract


class _TokenTable:
    def __init__(self, known: dict[str, str]) -> None:
        self.known = dict(known)

    async def find_token(
        self, secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> Any:
        key = self.known.get(secret)
        if key is None:
            return None
        return SimpleNamespace(key=key, user=SimpleNamespace(name=key))


def _serving(label: str) -> Any:
    async def _app(scope: Any, receive: Any, send: Any) -> None:
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": label.encode()})

    return _app


async def _ask(router: PrincipalRouter, token: str) -> httpx2.Response:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(
            app=router, raise_app_exceptions=False, client=("10.0.0.1", 1)
        ),
        base_url="http://test",
    ) as client:
        return await client.post(
            "/mcp", headers={"Authorization": f"Bearer {token}"}
        )


def _router_of(accounts: _TokenTable, seconds: float) -> PrincipalRouter:
    return PrincipalRouter(
        cast(Any, accounts),
        lambda principal: _serving(principal.key),
        cache_seconds=seconds,
    )


def test_default_token_cache_lifetime_is_five_seconds() -> None:
    assert math.isclose(CACHE_SECONDS, 5.0)


async def test_removed_token_is_refused_after_cache_lifetime() -> None:
    accounts = _TokenTable({"t": "ann"})
    router = _router_of(accounts, 0.2)
    assert (await _ask(router, "t")).status_code == 200
    del accounts.known["t"]
    assert (await _ask(router, "t")).status_code == 200
    await asyncio.sleep(0.3)
    gone = await _ask(router, "t")
    assert gone.status_code == 401
    assert gone.headers["www-authenticate"] == "Bearer"


async def test_changed_role_takes_effect_after_cache_lifetime() -> None:
    accounts = _TokenTable({"t": "wide"})
    router = _router_of(accounts, 0.2)
    assert (await _ask(router, "t")).text == "wide"
    accounts.known["t"] = "narrow"
    assert (await _ask(router, "t")).text == "wide"
    await asyncio.sleep(0.3)
    assert (await _ask(router, "t")).text == "narrow"
