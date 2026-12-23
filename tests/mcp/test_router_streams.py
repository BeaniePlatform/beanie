"""Unit tests for MCP router header validation, LRU cache, startup failures, and stream revocation."""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest

from beanie.platform.mcp._router import PrincipalRouter
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.unit


class _EmptyAcceptingStore:
    def __init__(self) -> None:
        self.looked: list[str] = []

    async def find_token(
        self, secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> Any:
        self.looked.append(secret)
        return SimpleNamespace(key="k") if not secret.strip() else None


class _MappingStore:
    def __init__(self, known: dict[str, str]) -> None:
        self.known = dict(known)
        self.lookups: list[str] = []

    async def find_token(
        self, secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> Any:
        self.lookups.append(secret)
        key = self.known.get(secret)
        if key is None:
            return None
        return SimpleNamespace(key=key, user=SimpleNamespace(name=key))


class _SequenceStore:
    def __init__(self, answers: list[Any]) -> None:
        self.answers = list(answers)
        self.calls = 0

    async def find_token(
        self, _secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> Any:
        self.calls += 1
        answer = self.answers[min(self.calls, len(self.answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer


async def _ok_app(scope: Any, receive: Any, send: Any) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


class _BrokenApp:
    """ASGI app whose lifespan startup fails."""

    class _Router:
        @staticmethod
        def lifespan_context(_app: Any) -> "_BrokenApp._Context":
            return _BrokenApp._Context()

    router = _Router()

    class _Context:
        async def __aenter__(self) -> None:
            raise RuntimeError("startup failed")

        async def __aexit__(self, *exc: Any) -> bool:
            return False

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        raise AssertionError("must not be served")


class _OpenStreamApp:
    """ASGI app whose response stays open until signalled or cancelled."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.cancelled = False

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        self.started.set()
        try:
            await self.finish.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        await send({"type": "http.response.body", "body": b"done"})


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


async def _ask_raw(
    router: PrincipalRouter, authorization: bytes | None
) -> int:
    sent: list[dict[str, Any]] = []

    async def _receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        sent.append(message)

    headers: list[tuple[bytes, bytes]] = [(b"host", LOCALHOST.encode())]
    if authorization is not None:
        headers.append((b"authorization", authorization))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "headers": headers,
        "client": (LOCALHOST, 5000),
    }
    await router(scope, _receive, _send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    return int(start["status"])


def _router(accounts: Any, build: Any, **options: Any) -> PrincipalRouter:
    return PrincipalRouter(cast(Any, accounts), build, **options)


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        b"",
        b"Bearer",
        b"Bearer ",
        b"Bearer    ",
        b"bearer \t",
        b"Basic abc",
    ],
)
async def test_empty_or_malformed_authorization_is_unauthorized_without_lookup(
    authorization: bytes | None,
) -> None:
    accounts = _EmptyAcceptingStore()
    router = _router(accounts, lambda _principal: None)
    assert await _ask_raw(router, authorization) == 401
    assert [s for s in accounts.looked if not s.strip()] == []


async def test_failed_startup_evicts_runner_and_rebuilds_next_request() -> (
    None
):
    builds: list[str] = []

    def _build(principal: Any) -> Any:
        builds.append(principal.key)
        return _BrokenApp() if len(builds) == 1 else _ok_app

    router = _router(_MappingStore({"t": "ann"}), _build)
    first = await _post(router, "t")
    assert first.status_code == 500
    assert "ann" not in router._runners
    second = await _post(router, "t")
    assert second.status_code == 200
    assert builds == ["ann", "ann"]


async def test_failed_startup_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    router = _router(_MappingStore({"t": "ann"}), lambda _p: _BrokenApp())
    with caplog.at_level(logging.WARNING, logger="beanie.platform.mcp"):
        await _post(router, "t")
    assert "startup failed" in caplog.text


async def test_token_cache_evicts_least_recently_used_entry() -> None:
    accounts = _MappingStore({"a": "ka", "b": "kb", "c": "kc"})
    router = _router(
        accounts, lambda _p: _ok_app, cache_seconds=60, max_cached=2
    )
    await router._principal("a", "ip:1")
    await router._principal("b", "ip:1")
    await router._principal("a", "ip:1")
    await router._principal("c", "ip:1")
    accounts.lookups.clear()
    await router._principal("a", "ip:1")
    assert accounts.lookups == []
    await router._principal("b", "ip:1")
    assert accounts.lookups == ["b"]


async def _open_stream(
    router: PrincipalRouter, stream: _OpenStreamApp, token: str = "t"
) -> asyncio.Task[httpx2.Response]:
    task = asyncio.create_task(_post(router, token))
    await asyncio.wait_for(stream.started.wait(), 2)
    return task


async def test_open_stream_is_cancelled_when_token_is_removed() -> None:
    stream = _OpenStreamApp()
    accounts = _MappingStore({"t": "ann"})
    router = _router(accounts, lambda _p: stream, cache_seconds=0.05)
    task = await _open_stream(router, stream)
    del accounts.known["t"]
    await asyncio.wait_for(task, 3)
    assert stream.cancelled is True
    assert router._streams == set()


async def test_open_stream_is_cancelled_when_policy_key_changes() -> None:
    stream = _OpenStreamApp()
    accounts = _MappingStore({"t": "ann"})
    router = _router(accounts, lambda _p: stream, cache_seconds=0.05)
    task = await _open_stream(router, stream)
    accounts.known["t"] = "ann-lowered"
    await asyncio.wait_for(task, 3)
    assert stream.cancelled is True


async def test_open_stream_continues_while_token_stays_valid() -> None:
    stream = _OpenStreamApp()
    accounts = _MappingStore({"t": "ann"})
    router = _router(accounts, lambda _p: stream, cache_seconds=0.05)
    task = await _open_stream(router, stream)
    await asyncio.sleep(0.3)
    assert not task.done()
    assert stream.cancelled is False
    stream.finish.set()
    response = await asyncio.wait_for(task, 2)
    assert response.status_code == 200
    assert router._streams == set()


async def test_watch_task_stops_when_no_streams_remain() -> None:
    router = _router(
        _MappingStore({"t": "ann"}), lambda _p: _ok_app, cache_seconds=0.05
    )
    await _post(router, "t")
    await asyncio.sleep(0.2)
    assert router._watch is None or router._watch.done()


async def _run_check_sequence(
    answers: list[Any], **options: Any
) -> tuple[Any, _SequenceStore]:
    accounts = _SequenceStore(answers)
    router = _router(
        accounts, lambda _principal: None, cache_seconds=0.01, **options
    )

    async def _serve() -> None:
        await asyncio.sleep(5)

    task = asyncio.ensure_future(_serve())
    await asyncio.sleep(0)
    stream = router._open_stream("secret", "k")
    stream.task = task
    for _ in range(100):
        await asyncio.sleep(0.02)
        if stream.revoked or accounts.calls >= len(answers) + 5:
            break
    task.cancel()
    return stream, accounts


async def test_three_consecutive_failed_checks_revoke_stream() -> None:
    down = ConnectionError("database down")
    stream, accounts = await _run_check_sequence([down] * 50)
    assert stream.revoked
    assert accounts.calls == 3


async def test_single_failed_check_leaves_stream_open() -> None:
    down = ConnectionError("database down")
    who = SimpleNamespace(key="k")
    stream, _ = await _run_check_sequence([down, who, who, who, who, who])
    assert not stream.revoked


async def test_successful_check_resets_consecutive_failure_count() -> None:
    down = ConnectionError("database down")
    who = SimpleNamespace(key="k")
    stream, _ = await _run_check_sequence(
        [down, down, who, down, down, who, who, who]
    )
    assert not stream.revoked


async def test_max_failed_checks_setting_controls_revocation_threshold() -> (
    None
):
    down = ConnectionError("database down")
    stream, accounts = await _run_check_sequence(
        [down] * 50, max_failed_checks=1
    )
    assert stream.revoked
    assert accounts.calls == 1
