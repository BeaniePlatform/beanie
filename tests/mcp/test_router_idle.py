"""Overlapping requests that stop idle MCP applications neither fail nor stop an application in use."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest

from beanie.platform.mcp._router import PrincipalRouter

pytestmark = pytest.mark.feature


class _Tokens:
    """Four known clients, one application each."""

    async def find_token(
        self, secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> Any:
        if secret not in {"ann", "bob", "cy", "dan"}:
            return None
        return SimpleNamespace(key=secret, user=SimpleNamespace(name=secret))


class _Shop:
    """Builds one ASGI application per client and records what happens to it.
    The shutdown of the client `slow` announces itself in `stopping` and then
    waits for `may_finish`. The response of the application labelled `held`
    ("name:number of the build") announces itself in `held_started` and waits
    for `release`."""

    def __init__(self, slow: str, held: str = "") -> None:
        self.slow = slow
        self.held = held
        self.stopping = asyncio.Event()
        self.may_finish = asyncio.Event()
        self.held_started = asyncio.Event()
        self.release = asyncio.Event()
        self.built: list[str] = []
        self.stopped: list[str] = []

    def build(self, principal: Any) -> Any:
        self.built.append(principal.key)
        return _Application(self, principal.key, len(self.built))


class _Application:
    def __init__(self, shop: _Shop, name: str, number: int) -> None:
        self.shop = shop
        self.name = name
        self.number = number
        self.router = self

    def lifespan_context(self, _app: Any) -> Any:
        return _Lifespan(self)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        label = f"{self.name}:{self.number}"
        if label == self.shop.held:
            self.shop.held_started.set()
            await self.shop.release.wait()
        await send({"type": "http.response.body", "body": label.encode()})


class _Lifespan:
    def __init__(self, application: _Application) -> None:
        self.application = application

    async def __aenter__(self) -> None:
        await asyncio.sleep(0)

    async def __aexit__(self, *exc: Any) -> bool:
        shop = self.application.shop
        if self.application.name == shop.slow:
            shop.stopping.set()
            await shop.may_finish.wait()
        shop.stopped.append(
            f"{self.application.name}:{self.application.number}"
        )
        return False


@asynccontextmanager
async def _running(router: PrincipalRouter) -> AsyncIterator[None]:
    """The router between its lifespan startup and shutdown, which stops
    every application, so none outlives the test."""
    inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def _send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)

    serving = asyncio.create_task(
        router({"type": "lifespan"}, inbox.get, _send)
    )
    await inbox.put({"type": "lifespan.startup"})
    try:
        yield
    finally:
        await inbox.put({"type": "lifespan.shutdown"})
        await asyncio.wait_for(serving, 5)


async def _post(router: PrincipalRouter, token: str) -> httpx2.Response:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(
            app=router, raise_app_exceptions=False, client=("10.0.0.1", 1)
        ),
        base_url="http://test",
    ) as client:
        return await client.post(
            "/mcp", headers={"Authorization": f"Bearer {token}"}
        )


def _router(shop: _Shop) -> PrincipalRouter:
    return PrincipalRouter(
        cast(Any, _Tokens()),
        shop.build,
        cache_seconds=60,
        idle_seconds=3600.0,
    )


async def test_request_whose_idle_application_was_stopped_meanwhile_succeeds() -> (
    None
):
    shop = _Shop(slow="ann")
    router = _router(shop)
    async with _running(router):
        await _post(router, "ann")
        await _post(router, "dan")
        router.idle_seconds = 0.0  # both are idle now
        # bob's request finds ann and dan idle and starts stopping ann
        first = asyncio.create_task(_post(router, "bob"))
        await asyncio.wait_for(shop.stopping.wait(), 5)
        # cy's request stops dan meanwhile
        second = await _post(router, "cy")
        shop.may_finish.set()
        answer = await first
        assert (answer.status_code, answer.text.split(":")[0]) == (200, "bob")
        assert (second.status_code, second.text.split(":")[0]) == (200, "cy")
        assert sorted(shop.stopped) == ["ann:1", "dan:2"]


async def test_application_built_during_a_slow_stop_is_not_stopped_mid_request() -> (
    None
):
    shop = _Shop(slow="ann", held="cy:3")
    router = _router(shop)
    async with _running(router):
        await _post(router, "ann")
        await _post(router, "cy")
        router.idle_seconds = 0.0  # both are idle now
        # bob's request lists ann and cy as idle and starts stopping ann
        stopping = asyncio.create_task(_post(router, "bob"))
        await asyncio.wait_for(shop.stopping.wait(), 5)
        # cy returns: this request stops the old cy, builds a new one, and
        # the new one is serving
        serving = asyncio.create_task(_post(router, "cy"))
        await asyncio.wait_for(shop.held_started.wait(), 5)
        shop.may_finish.set()
        answer = await stopping
        assert answer.status_code == 200
        assert "cy:3" not in shop.stopped, "stopped while it served a request"
        shop.release.set()
        response = await serving
        assert (response.status_code, response.text) == (200, "cy:3")


async def test_cancelled_sweep_still_stops_the_other_idle_applications() -> (
    None
):
    shop = _Shop(slow="ann")
    router = _router(shop)
    async with _running(router):
        await _post(router, "ann")
        await _post(router, "dan")
        router.idle_seconds = 0.0  # both are idle now
        sweeping = asyncio.create_task(_post(router, "bob"))
        await asyncio.wait_for(shop.stopping.wait(), 5)
        sweeping.cancel()
        await asyncio.gather(sweeping, return_exceptions=True)
        shop.may_finish.set()
        for _ in range(100):
            await asyncio.sleep(0)
            if len(shop.stopped) == 2:
                break
        assert sorted(shop.stopped) == ["ann:1", "dan:2"]


async def test_shutdown_in_the_middle_of_a_sweep_waits_for_every_stop() -> (
    None
):
    shop = _Shop(slow="ann")
    router = _router(shop)
    inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def _send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)

    lifespan = asyncio.create_task(
        router({"type": "lifespan"}, inbox.get, _send)
    )
    await inbox.put({"type": "lifespan.startup"})
    await _post(router, "ann")
    await _post(router, "dan")
    router.idle_seconds = 0.0  # both are idle now
    sweeping = asyncio.create_task(_post(router, "bob"))
    await asyncio.wait_for(shop.stopping.wait(), 5)
    await inbox.put({"type": "lifespan.shutdown"})
    for _ in range(20):
        await asyncio.sleep(0)
    shop.may_finish.set()
    await asyncio.wait_for(lifespan, 5)
    assert "ann:1" in shop.stopped
    assert "dan:2" in shop.stopped
    await asyncio.gather(sweeping, return_exceptions=True)


# characterization (green before the fix): a request in progress keeps its application
async def test_application_with_a_request_in_progress_is_not_stopped() -> None:
    shop = _Shop(slow="", held="cy:1")
    router = _router(shop)
    async with _running(router):
        serving = asyncio.create_task(_post(router, "cy"))
        await asyncio.wait_for(shop.held_started.wait(), 5)
        router.idle_seconds = 0.0  # cy has been quiet longer than this
        await _post(router, "bob")
        assert "cy:1" not in shop.stopped
        shop.release.set()
        response = await serving
        assert (response.status_code, response.text) == (200, "cy:1")


# characterization (green before the fix): the table entry built during a sweep is not orphaned
async def test_application_built_during_a_sweep_stays_in_the_table() -> None:
    shop = _Shop(slow="ann", held="cy:3")
    router = _router(shop)
    async with _running(router):
        await _post(router, "ann")
        await _post(router, "cy")
        router.idle_seconds = 0.0  # both are idle now
        sweeping = asyncio.create_task(_post(router, "bob"))
        await asyncio.wait_for(shop.stopping.wait(), 5)
        serving = asyncio.create_task(_post(router, "cy"))
        await asyncio.wait_for(shop.held_started.wait(), 5)
        shop.may_finish.set()
        await sweeping
        shop.release.set()
        await serving
        router.idle_seconds = 3600.0
        again = await _post(router, "cy")
        assert (again.status_code, again.text) == (200, "cy:3")
        assert shop.built == ["ann", "cy", "cy", "bob"]
