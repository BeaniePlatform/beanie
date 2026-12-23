"""
Sending each client of a server to an MCP application of its own.

A token belongs to one user through their roles, and what it may do is the
narrowest of the merged roles, the token's own limit and the server's mode. Every
distinct policy gets an application built for it, so sessions are kept apart
by construction: a session id from one client means nothing to another.

Tokens are looked up in the service collection, with a short cache so a busy
client does not cost a database round trip on every message. A deleted
token, a lowered role or an expired token stops working within the cache
time (five seconds), and a changed policy simply gets a new application.

Two limits keep a long-running server small and cheap. An application that
has had no request for ten minutes is stopped and built again when its client
returns. And the lookups of tokens that turn out to be unknown are limited, so
that a flood of made-up tokens does not become a load on the database:

- for each source (the client address) and start of a token: 30 in 10 seconds;
- for each source: 300 in 10 seconds (made-up tokens differ in their start);
- for the whole server: 3000 in 10 seconds.

A lookup over a limit gets 429 with a Retry-After header and no database
read. A token that was valid lately (the router remembers it for ten minutes)
is never counted against these limits and never refused by them, so a flood
cannot lock out the clients that are known, also when every client has the
address of a proxy. A token that has not been seen valid by this server yet
(a first request after a start) waits while its source is over a limit.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections import Counter
from collections.abc import Callable
from functools import partial
from typing import Any

from beanie._net import limit_key
from beanie._sliding import SlidingCount
from beanie.exceptions import StateError
from beanie.exceptions._mcp import _FloodedError
from beanie.platform.access._accounts import Accounts, hash_token
from beanie.platform.access._principal import Principal

CACHE_SECONDS = 5.0
MAX_CACHED = 1000
IDLE_SECONDS = 600.0
MAX_FAILED_LOOKUPS = 30  # unknown tokens: one source, one start of a token
MAX_FAILED_PER_SOURCE = 300  # unknown tokens: one source, any start
MAX_FAILED_TOTAL = 3000  # unknown tokens: every source together
FAILED_WINDOW = 10.0
MAX_SOURCES = 10_000
MAX_KNOWN = 10_000
KNOWN_SECONDS = 600.0
MAX_FAILED_CHECKS = (
    3  # an open stream: checks of its token that failed in a row
)
MAX_CHECKS_AT_ONCE = 10  # lookups of open-stream tokens in one round
TOKEN_PREFIX = 8
FLOOD_PREFIX = 12  # "bmcp_" and seven random characters
PROXY_WARN_TOKENS = 5  # this many tokens, all from one address: say so


class _Stream:
    """A request that is being served: what it was let in with, and the task
    that serves it, so it can be ended when the token stops being valid."""

    def __init__(self, secret: str, key: str, task: asyncio.Task[Any]) -> None:
        self.secret = secret
        self.key = key
        self.task = task
        self.revoked = False
        self.started = False  # the response has begun: its status is sent
        self.failed_checks = 0


class _Runner:
    """Runs the startup and shutdown of one application in its own task."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._error: Exception | None = None
        self.busy = 0
        self.last_used = time.monotonic()
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        context = getattr(self.app, "router", None)
        try:
            if context is None:
                self._ready.set()
                await self._stop.wait()
                return
            async with context.lifespan_context(self.app):
                self._ready.set()
                await self._stop.wait()
        except Exception as error:
            # the request that waits for the start gets the error; the
            # operator finds the reason in the log
            logging.getLogger("beanie.platform.mcp").warning(
                "an application of the router failed: %s: %s",
                type(error).__name__,
                error,
            )
            self._error = error
            self._ready.set()

    def touch(self) -> None:
        self.last_used = time.monotonic()

    async def started(self) -> None:
        await self._ready.wait()
        if self._error is not None:
            raise self._error

    def request_stop(self) -> None:
        """Tell the application to stop, without waiting for it."""
        self._stop.set()

    def finished(self, then: Callable[[], None]) -> None:
        """Call `then` when the application has stopped."""
        self._task.add_done_callback(lambda _task: then())

    async def stop(self) -> None:
        self._stop.set()
        try:
            # shielded: a waiter that is cancelled does not cancel the stop
            await asyncio.shield(self._task)
        except Exception as error:
            logging.getLogger("beanie.platform.mcp").warning(
                "an application of the router did not stop cleanly: %s: %s",
                type(error).__name__,
                error,
            )


class PrincipalRouter:
    def __init__(
        self,
        accounts: Accounts,
        build_app: Callable[[Principal], Any],
        *,
        non_sensitive: frozenset[str] = frozenset(),
        cache_seconds: float = CACHE_SECONDS,
        max_cached: int = MAX_CACHED,
        idle_seconds: float = IDLE_SECONDS,
        max_failed_lookups: int = MAX_FAILED_LOOKUPS,
        failed_window: float = FAILED_WINDOW,
        max_failed_per_source: int = MAX_FAILED_PER_SOURCE,
        max_failed_total: int = MAX_FAILED_TOTAL,
        known_seconds: float = KNOWN_SECONDS,
        max_failed_checks: int = MAX_FAILED_CHECKS,
    ) -> None:
        self.accounts = accounts
        self.build_app = build_app
        # the collections whose models hold no sensitive field: the index the
        # merge of the roles of a token reads
        self.non_sensitive = non_sensitive
        self.cache_seconds = cache_seconds
        self._cache: dict[str, tuple[float, Principal | None]] = {}
        self.max_cached = max_cached
        self.idle_seconds = idle_seconds
        self.max_failed_lookups = max_failed_lookups
        self.failed_window = failed_window
        self.max_failed_per_source = max_failed_per_source
        self.max_failed_total = max_failed_total
        self.known_seconds = known_seconds
        self.max_failed_checks = max_failed_checks
        # unknown tokens lately: by source, by (source, start of the token)
        # and all of them; a token seen valid is in `_known` (memory only, so
        # remembering it costs no database read)
        self._failed: dict[str, SlidingCount] = {}
        self._failed_starts: dict[tuple[str, str], SlidingCount] = {}
        self._failed_all = SlidingCount(failed_window)
        # lookups of unknown tokens that are running now: they count against
        # the same limits as the finished ones, so a burst cannot all pass
        # the check before the first of them has an answer
        self._pending: Counter[str | tuple[str, str] | None] = Counter()
        self._known: dict[str, float] = {}
        self._seen_tokens: set[str] = set()
        self._seen_sources: set[str] = set()
        self._warned_one_address = False
        # sources that sent a valid token lately: the ceiling of the whole
        # server does not stop them (their own ceilings still do)
        self._trusted: dict[str, float] = {}
        self._runners: dict[str, _Runner] = {}
        self._stopping: set[_Runner] = set()
        self._streams: set[_Stream] = set()
        self._watch: asyncio.Task[None] | None = None

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        kind = scope["type"]
        if kind == "lifespan":
            await self._lifespan(receive, send)
        elif kind == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        elif kind == "http":
            await self._http(scope, receive, send)

    # ------------------------------------------------------------------ http

    async def _http(self, scope: Any, receive: Any, send: Any) -> None:
        headers = dict(scope.get("headers", []))
        scheme, _, value = headers.get(b"authorization", b"").partition(b" ")
        token = value.strip().decode(errors="replace")
        try:
            principal = (
                await self._principal(token, self._source(scope, token))
                if scheme.lower() == b"bearer"
                else None
            )
        except _FloodedError as flood:
            await self._respond(
                send,
                429,
                b"too many requests",
                [(b"retry-after", str(flood.retry_after).encode())],
            )
            return
        if principal is None:
            await self._respond(
                send, 401, b"unauthorized", [(b"www-authenticate", b"Bearer")]
            )
            return
        runner = await self._runner(principal)
        runner.busy += 1
        stream = self._open_stream(token, principal.key)

        async def tracked(message: Any) -> None:
            if message["type"] == "http.response.start":
                stream.started = True
            await send(message)

        try:
            await runner.app(scope, receive, tracked)
        except asyncio.CancelledError:
            if not stream.revoked:
                raise
            # the token was deleted or its policy changed: the stream ends,
            # with 401 when nothing was sent yet
            with contextlib.suppress(Exception):
                if stream.started:
                    await send(
                        {
                            "type": "http.response.body",
                            "body": b"",
                            "more_body": False,
                        }
                    )
                else:
                    await self._respond(
                        send,
                        401,
                        b"unauthorized",
                        [(b"www-authenticate", b"Bearer")],
                    )
        finally:
            self._streams.discard(stream)
            runner.busy -= 1
            runner.touch()

    def _open_stream(self, token: str, key: str) -> _Stream:
        task = asyncio.current_task()
        if task is None:
            raise StateError(
                "a stream was opened outside of a task",
                hint="This is a bug in Beanie: report it.",
            )
        stream = _Stream(token, key, task)
        self._streams.add(stream)
        if self._watch is None or self._watch.done():
            self._watch = asyncio.create_task(self._watch_streams())
        return stream

    async def _watch_streams(self) -> None:
        """While a stream is open, look at its token again as often as the
        token cache lets a change through, and end the stream when the token
        is gone or its policy is not the one it was let in with (the same
        limit as for a new request: about the cache time). A check that fails
        (the database is down) is counted; `max_failed_checks` in a row end
        the stream too, a good check counts from zero."""
        while self._streams:
            await asyncio.sleep(max(self.cache_seconds, 0.01))
            by_token: dict[str, list[_Stream]] = {}
            for stream in list(self._streams):
                by_token.setdefault(stream.secret, []).append(stream)
            limit = asyncio.Semaphore(MAX_CHECKS_AT_ONCE)
            await asyncio.gather(
                *(
                    self._check_token(secret, streams, limit)
                    for secret, streams in by_token.items()
                )
            )

    async def _check_token(
        self, secret: str, streams: list[_Stream], limit: asyncio.Semaphore
    ) -> None:
        """One look at a token for all the streams that were let in with it."""
        try:
            async with limit:
                principal = await self.accounts.find_token(
                    secret, non_sensitive=self.non_sensitive
                )
        except Exception as error:
            for stream in streams:
                stream.failed_checks += 1
            logging.getLogger("beanie.platform.mcp").warning(
                "a token could not be looked at again (%d of %d): %s: %s",
                max(stream.failed_checks for stream in streams),
                self.max_failed_checks,
                type(error).__name__,
                error,
            )
            for stream in streams:
                if stream.failed_checks >= self.max_failed_checks:
                    # a check that cannot be made must not keep a
                    # revoked token alive
                    self._revoke(stream)
            return
        for stream in streams:
            stream.failed_checks = 0
            if principal is None or principal.key != stream.key:
                self._revoke(stream)

    def _revoke(self, stream: _Stream) -> None:
        stream.revoked = True
        stream.task.cancel()
        self._streams.discard(stream)

    @staticmethod
    def _source(scope: Any, token: str) -> str:
        """Who the request comes from: the client address, or when the server
        gives none, the start of the token (never everyone at once)."""
        client = scope.get("client")
        if client and client[0]:
            return f"ip:{limit_key(str(client[0]))}"
        return f"token:{token[:TOKEN_PREFIX]}"

    async def _principal(
        self, secret: str, source: str = ""
    ) -> Principal | None:
        if not secret:
            return None
        key = hash_token(secret)
        cached = self._cache.get(key)
        if cached is not None and cached[0] > time.monotonic():
            # used just now: it is the last to be dropped
            self._cache[key] = self._cache.pop(key)
            return cached[1]
        known = self._is_known(key)
        if not known:
            self._check_flood(source, secret)
        keys = (source, (source, secret[:FLOOD_PREFIX]), None)
        if not known:
            self._pending.update(keys)
        try:
            principal = await self.accounts.find_token(
                secret, non_sensitive=self.non_sensitive
            )
        finally:
            if not known:
                self._pending.subtract(keys)
                self._pending += Counter()  # drops the keys at zero
        if principal is None:
            self._known.pop(key, None)
            self._note_failure(source, secret)
        else:
            self._know(key)
            self._trust(source)
            self._note_client(source, key)
        self._remember(key, principal)
        return principal

    # ---------------------------------------------------------------- flood

    def _is_known(self, key: str) -> bool:
        until = self._known.get(key)
        if until is None:
            return False
        if until <= time.monotonic():
            del self._known[key]
            return False
        return True

    def _trust(self, source: str) -> None:
        self._trusted.pop(source, None)
        while len(self._trusted) >= MAX_SOURCES:
            del self._trusted[next(iter(self._trusted))]
        self._trusted[source] = time.monotonic() + self.known_seconds

    def _is_trusted(self, source: str, now: float) -> bool:
        until = self._trusted.get(source)
        if until is None:
            return False
        if until <= now:
            del self._trusted[source]
            return False
        return True

    def _know(self, key: str) -> None:
        self._known.pop(key, None)
        while len(self._known) >= MAX_KNOWN:
            del self._known[next(iter(self._known))]
        self._known[key] = time.monotonic() + self.known_seconds

    def _wait(
        self,
        events: SlidingCount | None,
        limit: int,
        now: float,
        pending: int,
    ) -> int | None:
        """Seconds to wait when `events` (lookups of unknown tokens) and the
        `pending` ones that run now are over the `limit` in the window, None
        when they are not."""
        finished = events.count(now) if events is not None else 0
        if finished + pending < limit:
            return None
        oldest = events.oldest(now) if events is not None else None
        began = now if oldest is None else oldest
        return max(1, math.ceil(began + self.failed_window - now))

    def _check_flood(self, source: str, secret: str = "") -> None:
        """Refuse when this source, this start of a token, or the whole
        server made too many lookups of unknown tokens lately.
        Known tokens are never asked."""
        now = time.monotonic()
        pair = (source, secret[:FLOOD_PREFIX])
        waits = [
            self._wait(
                self._failed_starts.get(pair),
                self.max_failed_lookups,
                now,
                self._pending[pair],
            ),
            self._wait(
                self._failed.get(source),
                self.max_failed_per_source,
                now,
                self._pending[source],
            ),
        ]
        if not self._is_trusted(source, now):
            waits.append(
                self._wait(
                    self._failed_all,
                    self.max_failed_total,
                    now,
                    self._pending[None],
                )
            )
        due = [wait for wait in waits if wait is not None]
        if due:
            raise _FloodedError(max(due))

    def _note_failure(self, source: str, secret: str = "") -> None:
        now = time.monotonic()
        if source not in self._failed:
            while len(self._failed) >= MAX_SOURCES:
                del self._failed[next(iter(self._failed))]
            self._failed[source] = SlidingCount(self.failed_window)
        self._failed[source].add(now)
        pair = (source, secret[:FLOOD_PREFIX])
        if pair not in self._failed_starts:
            while len(self._failed_starts) >= MAX_SOURCES:
                del self._failed_starts[next(iter(self._failed_starts))]
            self._failed_starts[pair] = SlidingCount(self.failed_window)
        self._failed_starts[pair].add(now)
        self._failed_all.add(now)
        self._failed_all.count(now)

    def _note_client(self, source: str, key: str) -> None:
        """Say once when every client seen so far has the same address: a
        reverse proxy that does not pass the client address on."""
        if self._warned_one_address:
            return
        if len(self._seen_tokens) < 100:
            self._seen_tokens.add(key)
        if len(self._seen_sources) < 3:
            self._seen_sources.add(source)
        if len(self._seen_tokens) >= PROXY_WARN_TOKENS and (
            len(self._seen_sources) == 1
        ):
            self._warned_one_address = True
            where = source.removeprefix("ip:")
            logging.getLogger("beanie.platform.mcp").warning(
                "all %s tokens seen so far come from the same address (%s). "
                "Behind a reverse proxy every client has that address, so "
                "their limits are shared. Pass the client address on: run "
                "`beanie mcp` with --proxy-headers and --forwarded-allow-ips "
                "set to the address of the proxy (%s).",
                len(self._seen_tokens),
                where,
                where,
            )

    def _remember(self, key: str, principal: Principal | None) -> None:
        now = time.monotonic()
        if len(self._cache) >= self.max_cached:
            for stale in [
                k for k, (until, _) in self._cache.items() if until <= now
            ]:
                del self._cache[stale]
        while len(self._cache) >= self.max_cached:
            del self._cache[next(iter(self._cache))]
        self._cache[key] = (now + self.cache_seconds, principal)

    async def _runner(self, principal: Principal) -> _Runner:
        await self._drop_idle()
        runner = self._runners.get(principal.key)
        if runner is None:
            # no await between the check and the entry, so two requests of a
            # new client cannot both build an application
            runner = _Runner(self.build_app(principal))
            self._runners[principal.key] = runner
        try:
            await runner.started()
        except Exception:
            # an application that could not start must not stay in the
            # table: the next request builds it again
            if self._runners.get(principal.key) is runner:
                del self._runners[principal.key]
            await runner.stop()
            raise
        runner.touch()
        return runner

    async def _drop_idle(self) -> None:
        """Stop applications that have had no request for a long time."""
        horizon = time.monotonic() - self.idle_seconds
        gone = {
            key: runner
            for key, runner in self._runners.items()
            if runner.last_used < horizon and runner.busy == 0
        }
        # all leave the table before the first await: a request that comes
        # while one is stopping finds none of them and builds its own
        # and every one is told to stop at once, so that a request cancelled
        # in the first stop leaves none running; the shutdown of the server
        # waits for those that are still stopping
        for key, runner in gone.items():
            del self._runners[key]
            self._stopping.add(runner)
            runner.finished(partial(self._stopping.discard, runner))
            runner.request_stop()
        for runner in gone.values():
            await runner.stop()

    @staticmethod
    async def _respond(
        send: Any, status: int, body: bytes, headers: list[tuple[bytes, bytes]]
    ) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-type", b"text/plain"), *headers],
            }
        )
        await send({"type": "http.response.body", "body": body})

    # -------------------------------------------------------------- lifespan

    async def _lifespan(self, receive: Any, send: Any) -> None:
        message = await receive()
        if message["type"] != "lifespan.startup":
            return
        await send({"type": "lifespan.startup.complete"})
        await receive()  # lifespan.shutdown
        if self._watch is not None:
            self._watch.cancel()
        runners = [*self._runners.values(), *self._stopping]
        self._runners = {}
        for runner in runners:
            await runner.stop()
        await send({"type": "lifespan.shutdown.complete"})
