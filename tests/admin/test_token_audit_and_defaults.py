"""Admin panel token creation defaults to 90 days, logs token_create, and states non-admin scope."""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._journal import Journal
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import SERVER_SECRET, AdminClient, csrf_from_html
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    return found


@pytest.fixture
async def server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    first: list[AdminClient] = []
    async with AsyncExitStack() as stack:

        async def start(**options: Any) -> AdminClient:
            if not first:
                first.append(
                    await make_client(CONFIG, signed_in=False, **options)
                )
                return first[0]
            client = await stack.enter_async_context(
                AdminClient(
                    transport=httpx2.ASGITransport(app=first[0].app),
                    base_url="http://testserver",
                    headers={"Host": LOCALHOST},
                )
            )
            client.app = first[0].app
            return client

        yield start


async def logged_in(server: Callable[..., Any], name: str) -> AdminClient:
    client = await server()
    response = await client.post(
        "/login",
        data={"username": name, "password": PASSWORD},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert response.status_code == 303
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)
    return client


async def test_admin_tokens_page_logs_token_create_and_states_non_admin(
    server: Callable[..., Any],
    accounts: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await logged_in(server, "root")

    page = await client.get("/account/tokens")
    assert page.status_code == 200
    body_lower = page.text.lower()
    assert "a token can do what you can" not in body_lower
    assert "everything you may do now" not in body_lower
    assert "never an administrator" in body_lower or (
        "data rights" in body_lower
    )

    today = dt.datetime.now(dt.UTC).date()
    created = await client.post(
        "/account/tokens",
        data={"name": "laptop", "way": "mine"},
    )
    assert created.status_code == 200

    yearly = await client.post(
        "/account/tokens",
        data={"name": "yearly", "way": "mine", "expires": "1y"},
    )
    assert yearly.status_code == 200

    endless = await client.post(
        "/account/tokens",
        data={"name": "endless", "way": "mine", "expires": "never"},
    )
    assert endless.status_code == 200

    bad_expiry = await client.post(
        "/account/tokens",
        data={"name": "bad", "way": "mine", "expires": "3m"},
    )
    assert bad_expiry.status_code == 400
    assert "choose one of the expiry times offered" in bad_expiry.text.lower()

    by_name = {tok.name: tok for tok in await accounts.tokens("root")}
    assert set(by_name) == {"laptop", "yearly", "endless"}
    assert by_name["laptop"].expires == today + dt.timedelta(days=90)
    assert by_name["yearly"].expires == today + dt.timedelta(days=365)
    assert by_name["endless"].expires is None

    journal = Journal(scratch_db, "_beanie_admin")
    entries = [
        entry
        for entry in await journal.security_entries()
        if entry.action == "token_create"
    ]
    assert len(entries) == 3
    assert {entry.detail["after"] for entry in entries} == {
        "laptop",
        "yearly",
        "endless",
    }
    root_user = await accounts.get_user("root")
    for entry in entries:
        assert entry.status == "done"
        assert entry.user == root_user.id
        assert entry.detail["target"] == "root"
        assert entry.detail["before"] is None
        assert "bmcp_" not in str(entry.detail)
