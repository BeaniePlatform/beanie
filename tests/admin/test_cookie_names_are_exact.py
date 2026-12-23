"""Characterization: the cookies of the panel are matched by exact name and value, over HTTP (BEANI-988)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    AdminClient,
    cookie_from_response,
    open_embedded_client,
    panel_cookie_of,
    session_cookie_of,
)
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
FOREIGN = [
    "other=hello world",
    "flag",
    "empty=",
    'quoted="never closed',
    "analytics=a b c; flag",
    "theme=dark",
]


@pytest.mark.parametrize("foreign", FOREIGN)
async def test_a_foreign_cookie_does_not_let_a_wrong_start_key_in(
    make_client: Callable[..., Any], foreign: str
) -> None:
    client = await make_client(signed_in=False)
    for own in (f"beanie_admin_0={'x' * 32}", f"xbeanie_admin_0={KEY}"):
        for jar in (f"{foreign}; {own}", f"{own}; {foreign}"):
            page = await client.get("/", headers={"cookie": jar})
            assert page.status_code == 401, jar


@pytest.mark.parametrize("foreign", FOREIGN)
async def test_a_cookie_with_another_name_never_signs_a_server_person_in(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    foreign: str,
) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    config = AdminConfig(
        run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
    )
    client: AdminClient = await make_client(config, signed_in=False)
    done = await client.post(
        "/login",
        data={"username": "root", "password": PASSWORD},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    morsel, _ = cookie_from_response(done, session_cookie_of(client.app))
    assert morsel is not None
    named = session_cookie_of(client.app)
    other = f"x{named}={morsel.value}"
    # the control: the real cookie opens the panel
    async with AdminClient(
        transport=httpx2.ASGITransport(app=client.app),
        base_url="http://testserver",
        headers={
            "Host": LOCALHOST,
            "cookie": f"{named}={morsel.value}",
        },
    ) as real:
        assert (await real.get("/")).status_code == 200
    for jar in (f"{foreign}; {other}", f"{other}; {foreign}"):
        async with AdminClient(
            transport=httpx2.ASGITransport(app=client.app),
            base_url="http://testserver",
            headers={"Host": LOCALHOST, "cookie": jar},
        ) as stranger:
            page = await stranger.get("/")
        assert page.status_code == 303, jar
        assert page.headers["location"] == "/login?next=%2F", jar


@pytest.mark.parametrize("foreign", FOREIGN)
async def test_a_cookie_with_another_name_is_no_embedded_session(
    scratch_db: AsyncDatabase[Any], foreign: str
) -> None:
    async with open_embedded_client(scratch_db) as client:
        first = await client.get("/")
        morsel, _ = cookie_from_response(first, panel_cookie_of(client.app))
        assert morsel is not None
        other = f"x{panel_cookie_of(client.app)}={morsel.value}"
        for jar in (f"{foreign}; {other}", f"{other}; {foreign}"):
            again = await client.get("/", headers={"cookie": jar})
            renewed, _ = cookie_from_response(
                again, panel_cookie_of(client.app)
            )
            assert renewed is not None, jar  # a new session was started
            assert renewed.value != morsel.value, jar
