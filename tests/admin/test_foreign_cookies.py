"""Feature tests: a cookie of another application on the same host never signs a person out of the panel (BEANI-988)."""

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
from beanie.platform.admin._sessions import (
    login_csrf,
)
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    AdminClient,
    cookie_from_response,
    csrf_from_html,
    open_embedded_client,
    panel_cookie_of,
    session_cookie_of,
)
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
# what other applications put on the same host: a value with a space, a name
# without "=", an empty value, a quote that is never closed
FOREIGN = [
    "other=hello world",
    "flag",
    "empty=",
    'quoted="never closed',
    "analytics=a b c; flag",
]


@pytest.mark.parametrize("foreign", FOREIGN)
@pytest.mark.parametrize("before", [True, False])
async def test_the_start_key_cookie_works_next_to_a_foreign_cookie(
    make_client: Callable[..., Any], foreign: str, before: bool
) -> None:
    client = await make_client(signed_in=False)
    own = f"beanie_admin_0={KEY}"
    alone = await client.get("/", headers={"cookie": own})
    assert alone.status_code == 200
    jar = f"{foreign}; {own}" if before else f"{own}; {foreign}"
    page = await client.get("/", headers={"cookie": jar})
    assert page.status_code == 200, jar


@pytest.mark.parametrize("foreign", FOREIGN)
async def test_an_embedded_person_keeps_their_session_next_to_a_foreign_cookie(
    scratch_db: AsyncDatabase[Any], foreign: str
) -> None:
    async with open_embedded_client(scratch_db) as client:
        first = await client.get("/")
        assert first.status_code == 200
        morsel, _ = cookie_from_response(first, panel_cookie_of(client.app))
        assert morsel is not None
        named = panel_cookie_of(client.app)
        own = f"{named}={morsel.value}"
        csrf = csrf_from_html(first.text)

        plain = await client.get("/", headers={"cookie": own})
        assert cookie_from_response(plain, named) == (None, None)
        assert csrf_from_html(plain.text) == csrf

        mixed = await client.get("/", headers={"cookie": f"{foreign}; {own}"})
        assert mixed.status_code == 200
        assert cookie_from_response(mixed, named) == (None, None), (
            "the session was not found, so a new one was made"
        )
        assert csrf_from_html(mixed.text) == csrf


@pytest.mark.parametrize("foreign", FOREIGN)
async def test_a_person_of_the_server_stays_logged_in_next_to_a_foreign_cookie(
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
    assert done.status_code == 303
    morsel, _ = cookie_from_response(done, session_cookie_of(client.app))
    assert morsel is not None
    own = f"{session_cookie_of(client.app)}={morsel.value}"
    for jar in (own, f"{foreign}; {own}", f"{own}; {foreign}"):
        fresh = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=client.app),
            base_url="http://testserver",
            headers={"Host": LOCALHOST},
        )
        async with fresh:
            page = await fresh.get("/", headers={"cookie": jar})
        assert page.status_code == 200, jar
