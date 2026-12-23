"""Server side failures made on purpose with configureFailPoint. They need a
server started with `--setParameter enableTestCommands=1`. Without it the
test is skipped with a reason; with BEANIE_REQUIRE_FAILPOINTS set (CI) a
server without them fails the test."""

import asyncio
import contextvars
import fcntl
import hashlib
import os
import tempfile
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import IO, Any
from uuid import uuid4

from pymongo import AsyncMongoClient

from tests.support.database import server_dsn
from tests.support.requirements import unmet

REQUIRE_FAILPOINTS_VARIABLE = "BEANIE_REQUIRE_FAILPOINTS"
FAIL_COMMAND = "failCommand"
ALWAYS_ON = "alwaysOn"
APP_NAME = "appName"
LOCK_SECONDS_VARIABLE = "BEANIE_FAILPOINT_LOCK_SECONDS"
DEFAULT_LOCK_SECONDS = 120.0
POLL_SECONDS = 0.05

_holding: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "failpoint_holding", default=False
)
OFF = "off"


def unique_app_name() -> str:
    """A name for the client that meets a failpoint: pass it as `appName` to
    `AsyncMongoClient`. A failpoint lives on the server and would fail the
    commands of every parallel test; with the name only this client's
    commands fail."""
    return f"beanie-failpoint-{uuid4().hex[:12]}"


async def failpoints_supported(client: AsyncMongoClient[Any]) -> bool:
    """True when the server allows test commands. Read-only: it sends no
    `configureFailPoint`, so it cannot switch off the failpoint of another
    test."""
    reply = await client.admin.command("getParameter", 1, enableTestCommands=1)
    return bool(reply.get("enableTestCommands"))


def _lock_path() -> Path:
    key = hashlib.sha1(server_dsn().encode()).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"beanie-failpoint-{key}.lock"


async def _take(handle: IO[str], seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"the failpoint lock {_lock_path()} was not free in "
                    f"{seconds} s. Hint: another test holds a failpoint; "
                    f"raise {LOCK_SECONDS_VARIABLE} or find the test that "
                    "never ends"
                ) from None
            await asyncio.sleep(POLL_SECONDS)


@asynccontextmanager
async def _exclusive_server() -> AsyncIterator[None]:
    """One failpoint user per test server at a time, across processes (the
    workers of pytest-xdist): `failCommand` is ONE failpoint on the server, a
    second `configureFailPoint` replaces the first and every `off` ends
    another test's failpoint. A file lock keyed on the server address. A
    nested use in the same task would wait for itself and is refused."""
    if _holding.get():
        raise RuntimeError(
            "a nested failpoint() in the same task: the server has ONE "
            "failCommand and the outer block holds it. Hint: put both "
            "failing commands in one failpoint(data={'failCommands': [...]})"
        )
    seconds = float(
        os.environ.get(LOCK_SECONDS_VARIABLE, DEFAULT_LOCK_SECONDS)
    )
    with _lock_path().open("a") as handle:
        await _take(handle, seconds)
        token = _holding.set(True)
        try:
            yield
        finally:
            _holding.reset(token)


@asynccontextmanager
async def failpoint(
    client: AsyncMongoClient[Any],
    name: str = FAIL_COMMAND,
    mode: object = ALWAYS_ON,
    data: Mapping[str, object] | None = None,
) -> AsyncIterator[None]:
    """A failpoint that is on for the block and off at its end, only for the
    commands of `client`, which must have been made with
    `appName=unique_app_name()` (a failpoint is global on the server, so it
    is bound to the name of the client). Example, every insert fails with a
    write error:

        client = AsyncMongoClient(server_dsn(), appName=unique_app_name())
        data={"failCommands": ["insert"], "errorCode": 2}
    """
    app_name = client.options.pool_options.metadata.get("application", {}).get(
        "name"
    )
    if not app_name:
        raise ValueError(
            "the client has no appName, a failpoint would fail the commands "
            "of every parallel test. Hint: AsyncMongoClient(dsn, "
            "appName=unique_app_name())"
        )
    async with (
        _exclusive_server(),
        _armed(client, name, mode, data, app_name),
    ):
        yield


@asynccontextmanager
async def _armed(
    client: AsyncMongoClient[Any],
    name: str,
    mode: object,
    data: Mapping[str, object] | None,
    app_name: str,
) -> AsyncIterator[None]:
    if not await failpoints_supported(client):
        unmet(
            REQUIRE_FAILPOINTS_VARIABLE,
            "the test server was not started with enableTestCommands=1",
            "the server does not allow test commands (start mongod with "
            "--setParameter enableTestCommands=1)",
        )
    command: dict[str, object] = {
        "configureFailPoint": name,
        "mode": mode,
        "data": {**(data or {}), APP_NAME: app_name},
    }
    await client.admin.command(command)
    try:
        yield
    finally:
        await client.admin.command({"configureFailPoint": name, "mode": OFF})
