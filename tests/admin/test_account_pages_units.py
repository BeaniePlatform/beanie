"""Unit tests for account page helpers and empty-database waiting counts."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest
from pymongo.asynchronous.database import AsyncDatabase
from starlette.requests import Request

from beanie.auth import ADMINISTRATOR
from beanie.exceptions import UsageError
from beanie.platform.access import Principal, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._account_pages import AccountPages
from beanie.platform.admin._app import AdminState, PageRenderer
from beanie.platform.admin._security import SCOPE_PRINCIPAL
from beanie.platform.admin._sessions import SessionAuth
from tests.support.admin import SERVER_SECRET, UNIT_TAG

pytestmark = pytest.mark.unit


def request_for(principal: Principal, body: bytes = b"") -> Request:
    async def receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"type": "http.request", "body": body, "more_body": False}

    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/admin/users",
        "headers": [
            (b"content-type", b"application/x-www-form-urlencoded"),
        ],
        SCOPE_PRINCIPAL: principal,
    }
    return Request(scope, receive=receive)


async def real_account_pages(
    scratch_db: AsyncDatabase[Any],
) -> tuple[AccountPages, Accounts]:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    config = AdminConfig(run=RunMode.SERVER, secret=SERVER_SECRET)
    state = AdminState(config=config)
    state.database = scratch_db
    auth = SessionAuth(
        state.accounts, SERVER_SECRET, secure=False, tag=UNIT_TAG
    )
    render = PageRenderer(state, config, auth, "server")
    return AccountPages(state, render, auth), accounts


async def test_count_waiting_is_zero_without_a_database() -> None:
    config = AdminConfig()
    state = AdminState(config=config)
    assert state.database is None
    render = PageRenderer(state, config, cast(Any, None), "run")
    assert await render.count_waiting() == 0


async def test_an_unknown_action_of_the_users_page_is_an_error_not_a_delete(
    scratch_db: AsyncDatabase[Any],
) -> None:
    found, _ = await real_account_pages(scratch_db)
    who = Principal(name="root", roles=(ADMINISTRATOR,))
    with pytest.raises(UsageError, match="unknown action") as caught:
        await found.user_action(request_for(who, b"name=ann"), "bogus")
    assert "add, role, password and delete" in caught.value.beanie_hint
