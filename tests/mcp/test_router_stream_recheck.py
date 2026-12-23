"""An open MCP stream is re-checked once per token and round, and a revoked one ends cleanly."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest

from beanie.platform.mcp._router import MAX_CHECKS_AT_ONCE, PrincipalRouter

pytestmark = pytest.mark.feature


class _Tokens:
    """Known tokens; `first_lookup` is set by the first lookup after `arm()`."""

    def __init__(self, known: dict[str, str]) -> None:
        self.known = dict(known)
        self.looked: list[str] = []
        self.first_lookup = asyncio.Event()

    def arm(self) -> None:
        self.looked.clear()
        self.first_lookup.clear()

    async def find_token(
        self, secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> Any:
        self.looked.append(secret)
        self.first_lookup.set()
        key = self.known.get(secret)
        if key is None:
            return None
        return SimpleNamespace(key=key, user=SimpleNamespace(name=key))


class _OpenStream:
    """Starts the response, then keeps it open until it is cancelled."""

    def __init__(self, expected: int) -> None:
        self.started = 0
        self.expected = expected
        self.all_open = asyncio.Event()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        self.started += 1
        if self.started >= self.expected:
            self.all_open.set()
        await asyncio.Event().wait()


class _SilentUntilCancelled:
    """Sends nothing until the router ends the request."""

    def __init__(self) -> None:
        self.waiting = asyncio.Event()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        self.waiting.set()
        await asyncio.Event().wait()


@asynccontextmanager
async def _running(router: PrincipalRouter) -> AsyncIterator[None]:
    """The router between its lifespan startup and shutdown, which stops the
    watch of the streams and every application."""
    inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    sent: list[dict[str, Any]] = []

    async def _send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        sent.append(message)

    serving = asyncio.create_task(
        router({"type": "lifespan"}, inbox.get, _send)
    )
    await inbox.put({"type": "lifespan.startup"})
    try:
        yield
    finally:
        await inbox.put({"type": "lifespan.shutdown"})
        await asyncio.wait_for(serving, 5)
    assert sent[-1] == {"type": "lifespan.shutdown.complete"}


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


def _two_streams_each(
    router: PrincipalRouter,
) -> dict[str, list[asyncio.Task[httpx2.Response]]]:
    return {
        token: [asyncio.create_task(_post(router, token)) for _ in range(2)]
        for token in ("t", "u")
    }


async def test_two_streams_of_two_tokens_cost_one_lookup_per_token() -> None:
    tokens = _Tokens({"t": "ann", "u": "bob"})
    app = _OpenStream(expected=4)
    router = PrincipalRouter(
        cast(Any, tokens), lambda _p: app, cache_seconds=1.0
    )
    async with _running(router):
        posts = _two_streams_each(router)
        await asyncio.wait_for(app.all_open.wait(), 5)
        tokens.arm()
        await asyncio.wait_for(tokens.first_lookup.wait(), 5)
        await asyncio.sleep(0.1)
        looked = sorted(tokens.looked)
        for group in posts.values():
            for post in group:
                post.cancel()
        await asyncio.gather(*posts["t"], *posts["u"], return_exceptions=True)
    assert looked == ["t", "u"]


# characterization (green before the fix): the grouped re-check must keep the other tokens open
async def test_revoking_one_token_ends_only_its_streams() -> None:
    tokens = _Tokens({"t": "ann", "u": "bob"})
    app = _OpenStream(expected=4)
    router = PrincipalRouter(
        cast(Any, tokens), lambda _p: app, cache_seconds=1.0
    )
    async with _running(router):
        posts = _two_streams_each(router)
        await asyncio.wait_for(app.all_open.wait(), 5)
        del tokens.known["u"]
        done, _ = await asyncio.wait(posts["u"], timeout=5)
        assert len(done) == 2
        assert not any(post.done() for post in posts["t"])
        for post in posts["t"]:
            post.cancel()
        await asyncio.gather(*posts["t"], return_exceptions=True)


async def test_token_revoked_before_the_response_started_gets_401() -> None:
    tokens = _Tokens({"t": "ann"})
    app = _SilentUntilCancelled()
    router = PrincipalRouter(
        cast(Any, tokens), lambda _p: app, cache_seconds=0.05
    )
    sent: list[dict[str, Any]] = []

    async def _receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "headers": [(b"authorization", b"Bearer t")],
        "client": ("10.0.0.1", 1),
    }
    async with _running(router):
        serving = asyncio.create_task(router(scope, _receive, _send))
        await asyncio.wait_for(app.waiting.wait(), 5)
        del tokens.known["t"]
        await asyncio.wait_for(serving, 5)
    assert sent == [
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"text/plain"),
                (b"www-authenticate", b"Bearer"),
            ],
        },
        {"type": "http.response.body", "body": b"unauthorized"},
    ]


class _Counting:
    """Looks tokens up slowly and counts how many lookups are under way."""

    def __init__(self, count: int) -> None:
        self.active = 0
        self.most = 0
        self.done = 0
        self.count = count
        self.all_looked = asyncio.Event()
        self.armed = False

    async def find_token(
        self, secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> Any:
        if not self.armed:
            return SimpleNamespace(key=secret)
        self.active += 1
        self.most = max(self.most, self.active)
        for _ in range(5):
            await asyncio.sleep(0)
        self.active -= 1
        self.done += 1
        if self.done >= self.count:
            self.all_looked.set()
        return SimpleNamespace(key=secret)


def _open(router: PrincipalRouter, secret: str, key: str) -> Any:
    """An open stream whose task is one of its own, so ending it does not
    cancel the test."""
    stream = router._open_stream(secret, key)
    stream.task = asyncio.ensure_future(asyncio.Event().wait())
    return stream


# characterization (green before the fix): the lookups of a round stay bounded
async def test_a_round_looks_up_at_most_ten_tokens_at_once() -> None:
    tokens = _Counting(count=25)
    router = PrincipalRouter(
        cast(Any, tokens), lambda _p: None, cache_seconds=0.05
    )
    async with _running(router):
        streams = []
        for number in range(25):
            streams.append(_open(router, f"t{number}", f"t{number}"))
        tokens.armed = True
        await asyncio.wait_for(tokens.all_looked.wait(), 5)
        for stream in streams:
            stream.task.cancel()
    assert tokens.most == MAX_CHECKS_AT_ONCE


# characterization (green before the fix): each stream is judged against its own policy key
async def test_streams_of_one_token_with_different_policies_are_judged_each() -> (
    None
):
    tokens = _Tokens({"t": "new-policy"})
    router = PrincipalRouter(
        cast(Any, tokens), lambda _p: None, cache_seconds=0.05
    )
    async with _running(router):
        old = _open(router, "t", "old-policy")
        current = _open(router, "t", "new-policy")
        await asyncio.wait_for(tokens.first_lookup.wait(), 5)
        for _ in range(50):
            await asyncio.sleep(0.01)
            if old.revoked:
                break
        await asyncio.sleep(0.1)
    assert (old.revoked, current.revoked) == (True, False)


async def test_failed_check_ends_every_stream_of_the_token_and_logs_once_a_round(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _Down:
        async def find_token(
            self, secret: str, non_sensitive: frozenset[str] = frozenset()
        ) -> Any:
            raise ConnectionError("database down")

    router = PrincipalRouter(
        cast(Any, _Down()),
        lambda _p: None,
        cache_seconds=0.05,
        max_failed_checks=2,
    )
    with caplog.at_level(logging.WARNING, logger="beanie.platform.mcp"):
        async with _running(router):
            first = _open(router, "t", "k")
            second = _open(router, "t", "k")
            for _ in range(100):
                await asyncio.sleep(0.01)
                if first.revoked and second.revoked:
                    break
    assert (first.revoked, second.revoked) == (True, True)
    assert [r.getMessage() for r in caplog.records] == [
        "a token could not be looked at again (1 of 2): "
        "ConnectionError: database down",
        "a token could not be looked at again (2 of 2): "
        "ConnectionError: database down",
    ]
