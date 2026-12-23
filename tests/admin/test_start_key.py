"""Feature tests for admin start key generation, run mode validation, and empty-cookie refusal."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from pydantic import ValidationError
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import AdminSettingsError
from beanie.notebook import NotebookLimits
from beanie.platform.access import RunMode
from beanie.platform.admin import AdminConfig, create_admin_app, new_key
from beanie.platform.admin._security import KeyAuth, Protection
from tests.support.admin import KEY, LOCAL_COOKIE, SERVER_SECRET
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature


class _InnerApp:
    def __init__(self) -> None:
        self.reached = 0

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        self.reached += 1
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": b"ok"})


async def _ask(
    app: Any, *, query: bytes = b"", cookie: str | None = None
) -> dict[str, Any]:
    headers: list[tuple[bytes, bytes]] = [(b"host", LOCALHOST.encode())]
    if cookie is not None:
        headers.append((b"cookie", cookie.encode()))
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "root_path": "",
        "query_string": query,
        "headers": headers,
    }
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"type": "http.request", "body": b""}

    async def send(msg: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        sent.append(msg)

    await app(scope, receive, send)
    return next(m for m in sent if m["type"] == "http.response.start")


@pytest.mark.parametrize("run", list(RunMode))
def test_valid_run_modes_are_accepted(run: RunMode) -> None:
    assert AdminConfig(run=run).run is run


@pytest.mark.parametrize("run", ["Server", "serve", "", "LOCAL", " local"])
def test_invalid_run_mode_raises_validation_error(
    run: Any,
) -> None:
    with pytest.raises(ValidationError, match="run"):
        AdminConfig(run=run)


def test_local_guard_refuses_empty_key() -> None:
    with pytest.raises(AdminSettingsError, match="needs a key") as key_err:
        KeyAuth("")
    assert "secrets.token_urlsafe" in key_err.value.beanie_hint

    with pytest.raises(AdminSettingsError, match="needs a key") as prot_err:
        Protection(_InnerApp(), "", limits=NotebookLimits())
    assert "secrets.token_urlsafe" in prot_err.value.beanie_hint


async def test_empty_cookie_and_empty_query_key_are_refused() -> None:
    inner = _InnerApp()
    app = Protection(inner, KEY, limits=NotebookLimits())
    assert (await _ask(app, cookie=f"{LOCAL_COOKIE}="))["status"] == 401
    assert inner.reached == 0
    assert (await _ask(app, query=b"key="))["status"] == 401
    assert (await _ask(app, cookie=f"{LOCAL_COOKIE}={KEY}"))["status"] == 200


def test_new_key_has_high_entropy_and_is_unique() -> None:
    first, second = new_key(), new_key()
    assert first != second
    assert len(first) >= 43
    assert first.replace("-", "").replace("_", "").isalnum()


async def test_app_without_key_generates_and_prints_one_while_explicit_and_server_do_not(
    scratch_db: AsyncDatabase[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    app = create_admin_app(AdminConfig(), database=scratch_db)
    key = app.state.start_key
    assert len(key) >= 43
    shown = capsys.readouterr().err
    assert key in shown
    assert f"?key={key}" in shown

    async with (
        LifespanManager(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Host": LOCALHOST},
        ) as client,
    ):
        assert (await client.get("/")).status_code == 401
        entered = await client.get("/", params={"key": key})
        assert entered.status_code == 303
        assert key in entered.headers["set-cookie"]
        assert (
            await client.get("/", headers={"Cookie": f"{LOCAL_COOKIE}="})
        ).status_code == 401

    second = create_admin_app(AdminConfig(), database=scratch_db)
    capsys.readouterr()
    assert second.state.start_key != key

    explicit = create_admin_app(AdminConfig(key=KEY), database=scratch_db)
    assert explicit.state.start_key == KEY
    assert KEY not in capsys.readouterr().err

    server_app = create_admin_app(
        AdminConfig(run=RunMode.SERVER, secret=SERVER_SECRET),
        database=scratch_db,
    )
    assert server_app.state.start_key is None
    assert capsys.readouterr().err == ""
