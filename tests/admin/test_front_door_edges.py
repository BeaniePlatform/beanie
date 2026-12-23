"""Feature tests for admin front-door ASGI guards: non-ASCII headers/queries and database outages."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from beanie.notebook._limits import NotebookLimits
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin._security import (
    CSRF_HEADER,
    Guard,
    Protection,
    csrf_token,
)
from beanie.platform.admin._sessions import SessionAuth
from tests.support.admin import (
    KEY,
    LOCAL_COOKIE,
    SERVER_SECRET,
    UNIT_SESSION_COOKIE,
    UNIT_TAG,
    failpoint_database,
)
from tests.support.failpoint import failpoint
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature


class InnerApp:
    """Minimal ASGI app behind the guard that counts reached requests."""

    def __init__(self) -> None:
        self.reached = 0

    async def __call__(
        self, scope: dict[str, Any], receive: Any, send: Any
    ) -> None:
        self.reached += 1
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": b"ok"})


async def ask(
    app: Any,
    *,
    method: str = "GET",
    path: str = "/",
    query: bytes = b"",
    headers: list[tuple[bytes, bytes]] | tuple[tuple[bytes, bytes], ...] = (),
) -> tuple[int, dict[bytes, bytes], str]:
    scope: dict[str, Any] = {
        "type": "http",
        "method": method,
        "path": path,
        "root_path": "",
        "query_string": query,
        "headers": [(b"host", LOCALHOST.encode()), *headers],
    }
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"type": "http.request", "body": b""}

    async def send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        sent.append(message)

    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body"
    ).decode("utf-8", "replace")
    return start["status"], dict(start["headers"]), body


# -------------------------------------------------------------- not ASCII text


@pytest.fixture
def door() -> tuple[Protection, InnerApp]:
    inner = InnerApp()
    return Protection(inner, KEY, limits=NotebookLimits()), inner


async def test_a_key_that_is_not_ascii_in_the_address_is_401(
    door: tuple[Protection, InnerApp],
) -> None:
    app, inner = door
    status, _, body = await ask(app, query="key=é".encode())
    assert status == 401
    assert "Open the address printed at start" in body
    assert inner.reached == 0


async def test_an_address_that_is_not_utf8_is_401(
    door: tuple[Protection, InnerApp],
) -> None:
    app, inner = door
    status, _, body = await ask(app, query=b"key=\xff\xfe")
    assert status == 401
    assert "Open the address printed at start" in body
    assert inner.reached == 0


async def test_a_cookie_that_is_not_ascii_is_401(
    door: tuple[Protection, InnerApp],
) -> None:
    app, inner = door
    cookie = f"{LOCAL_COOKIE}=é".encode("latin-1")
    status, _, body = await ask(app, headers=[(b"cookie", cookie)])
    assert status == 401
    assert "Open the address printed at start" in body
    assert inner.reached == 0


async def test_a_csrf_header_that_is_not_ascii_is_403(
    door: tuple[Protection, InnerApp],
) -> None:
    app, inner = door
    status, _, body = await ask(
        app,
        method="POST",
        headers=[
            (b"cookie", f"{LOCAL_COOKIE}={KEY}".encode()),
            (CSRF_HEADER.encode(), "é".encode("latin-1")),
        ],
    )
    assert status == 403
    assert "the CSRF token is missing or wrong" in body
    assert inner.reached == 0


async def test_the_right_key_and_token_still_work(
    door: tuple[Protection, InnerApp],
) -> None:
    app, inner = door
    status, headers, _ = await ask(app, query=f"key={KEY}".encode())
    assert status == 303
    assert KEY.encode() in headers[b"set-cookie"]
    status, _, body = await ask(
        app,
        method="POST",
        headers=[
            (b"cookie", f"{LOCAL_COOKIE}={KEY}".encode()),
            (CSRF_HEADER.encode(), csrf_token(KEY).encode()),
        ],
    )
    assert status == 200
    assert body == "ok"
    assert inner.reached == 1


# ----------------------------------------------------------- a database away


def session_door(accounts_provider: Any) -> tuple[Guard, InnerApp]:
    inner = InnerApp()
    auth = SessionAuth(
        accounts_provider, SERVER_SECRET, secure=False, tag=UNIT_TAG
    )
    return Guard(inner, auth, limits=NotebookLimits()), inner


@pytest.mark.parametrize("at_connect", [False, True])
async def test_a_short_database_failure_is_503_and_keeps_the_cookie(
    at_connect: bool,
) -> None:
    async with failpoint_database("front_door_503") as db:
        accounts = Accounts(db)
        await accounts._start(indexes=True)

        async def get_accounts() -> Accounts:
            if at_connect:
                await db.command("ping")
            return accounts

        app, inner = session_door(get_accounts)
        async with failpoint(
            db.client,
            data={"failCommands": ["ping", "find"], "errorCode": 91},
        ):
            status, headers, body = await ask(
                app,
                path="/c/things",
                headers=[
                    (b"cookie", f"{UNIT_SESSION_COOKIE}=bns_secret".encode())
                ],
            )
        assert status == 503
        assert "the login cannot be checked now" in body
        assert b"set-cookie" not in headers
        assert inner.reached == 0


async def test_the_api_too_answers_503_not_a_login_redirect() -> None:
    async with failpoint_database("front_door_api_503") as db:
        accounts = Accounts(db)
        await accounts._start(indexes=True)

        async def get_accounts() -> Accounts:
            await asyncio.sleep(0)
            return accounts

        app, inner = session_door(get_accounts)
        async with failpoint(
            db.client,
            data={"failCommands": ["find"], "errorCode": 91},
        ):
            status, headers, body = await ask(
                app,
                path="/api/v1/status",
                headers=[
                    (b"cookie", f"{UNIT_SESSION_COOKIE}=bns_secret".encode())
                ],
            )
        assert status == 503
        assert "the login cannot be checked now" in body
        assert b"set-cookie" not in headers
        assert inner.reached == 0


async def test_no_cookie_still_goes_to_the_login_page_without_the_database() -> (
    None
):
    async with failpoint_database("front_door_no_cookie") as db:
        accounts = Accounts(db)

        async def get_accounts() -> Accounts:
            await accounts._start(indexes=True)
            return accounts

        app, _ = session_door(get_accounts)
        async with failpoint(
            db.client,
            data={"failCommands": ["find", "createIndexes"], "errorCode": 91},
        ):
            status, headers, _ = await ask(app, path="/c/things")
        assert status == 303
        assert b"/login" in headers[b"location"]
