"""
The two probe paths of a container, one implementation for the admin
panel and the MCP server.

`/health` says the process is alive: it never asks the database, so a slow
database does not get the container killed. `/ready` pings the database with
a timeout: 200 when it answers, 503 when it does not. Both answer
`{"status": ...}` and nothing else, and both are open to everyone (they say
nothing about the data).
"""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from pymongo.errors import PyMongoError

from beanie.exceptions import BeanieError

PROBE_PATHS = ("/health", "/ready")
READY_TIMEOUT_SECONDS = 2.0
READY_CACHE_SECONDS = 1.0
ALIVE = {"status": "ok"}
UNAVAILABLE = {"status": "unavailable"}

Ping = Callable[[], Awaitable[Any]]


async def is_ready(ping: Ping, timeout: float = READY_TIMEOUT_SECONDS) -> bool:
    """True when `ping` finishes in time. A failure of the driver or of the
    network, an error of Beanie (for example a database that was never
    given) and a timeout mean "not ready"; any other error is a bug and is
    raised."""
    try:
        async with asyncio.timeout(timeout):
            await ping()
    except (TimeoutError, PyMongoError, BeanieError, OSError):
        return False
    return True


async def ready_answer(
    ping: Ping, timeout: float = READY_TIMEOUT_SECONDS
) -> tuple[int, dict[str, str]]:
    """The status code and the body of `/ready`."""
    if await is_ready(ping, timeout):
        return 200, ALIVE
    return 503, UNAVAILABLE


class Probes:
    """An ASGI wrapper that answers `GET` and `HEAD` of the probe paths
    before anything else (no login, no host check) and hands the rest to
    the application."""

    def __init__(
        self,
        app: Any,
        ping: Ping,
        *,
        timeout: float = READY_TIMEOUT_SECONDS,
        cache_seconds: float = READY_CACHE_SECONDS,
    ) -> None:
        self.app = app
        self.ping = ping
        self.timeout = timeout
        self.cache_seconds = cache_seconds
        self._answer: tuple[float, int, dict[str, str]] | None = None
        self._asking: asyncio.Task[tuple[int, dict[str, str]]] | None = None

    async def _ready(self) -> tuple[int, dict[str, str]]:
        """`/ready` pings the database at most once in `cache_seconds`, and
        the requests that arrive while a ping runs wait for that ping, so
        neither a caller that asks in a loop nor many at once can load the
        connection pool."""
        now = time.monotonic()
        cached = self._answer
        if cached is not None and now - cached[0] < self.cache_seconds:
            return cached[1], cached[2]
        if self._asking is None:
            self._asking = asyncio.create_task(self._ask())
        return await asyncio.shield(self._asking)

    async def _ask(self) -> tuple[int, dict[str, str]]:
        try:
            status, body = await ready_answer(self.ping, self.timeout)
            self._answer = (time.monotonic(), status, body)
            return status, body
        finally:
            self._asking = None

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] in ("GET", "HEAD")
            and scope["path"] in PROBE_PATHS
        ):
            if scope["path"] == "/health":
                status, body = 200, ALIVE
            else:
                status, body = await self._ready()
            data = (
                b"" if scope["method"] == "HEAD" else json.dumps(body).encode()
            )
            await send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"cache-control", b"no-store"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": data})
            return
        await self.app(scope, receive, send)
