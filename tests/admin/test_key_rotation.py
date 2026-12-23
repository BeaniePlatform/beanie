"""Provider keys typed in the panel survive a change of the secret of the
panel, in the server and the embedded mode: an app that is started again with
a new secret stands for the panel after a rotation."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.auth import ADMINISTRATOR, Secrets
from beanie.platform.access import Principal, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    EMBEDDED_TOKEN,
    AdminClient,
    SessionClient,
    csrf_from_html,
    session_cookie_of,
)

pytestmark = pytest.mark.feature

KEY = "sk-ant-api-0123456789abcdef"
OLD = "o" * 40
NEW = "n" * 40
PASSWORD = "a long password"
SERVICE = "_beanie_admin"
KEYS = f"{SERVICE}_provider_keys"


def server(secret: str | Secrets) -> AdminConfig:
    return AdminConfig(
        run=RunMode.SERVER,
        secret=secret,
        secure_cookies=False,
        assistant=True,
    )


def embedded(secret: str | Secrets) -> AdminConfig:
    return AdminConfig(
        run=RunMode.EMBEDDED,
        secret=secret,
        secure_cookies=False,
        assistant=True,
    )


@pytest.fixture(autouse=True)
def environment(monkeypatch: Any) -> None:
    for name in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
async def people(scratch_db: AsyncDatabase[Any]) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)


async def sign_in(client: AdminClient, secret: str | Secrets) -> str:
    """Log in; the cookie of the session, ready to be given to another app."""
    signed = await client.post(
        "/login",
        data={"username": "root", "password": PASSWORD},
        headers={"x-csrf-token": login_csrf(secret)},
    )
    assert signed.status_code == 303
    name = session_cookie_of(client.app)
    return f"{name}={client.cookies[name]}"


async def with_cookie(client: AdminClient, cookie: str) -> AdminClient:
    client.headers["Cookie"] = cookie
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)
    return client


async def sealed(db: AsyncDatabase[Any]) -> bytes:
    (row,) = [r async for r in db[KEYS].find({})]
    value = row["keys"]["openai"]
    assert isinstance(value, bytes)
    return value


async def test_server_key_still_opens_after_the_secret_changed(
    make_client: Callable[..., Any],
    people: None,
    scratch_db: AsyncDatabase[Any],
) -> None:
    before = await make_client(server(OLD), signed_in=False)
    cookie = await sign_in(before, OLD)
    await with_cookie(before, cookie)
    await before.post("/keys/add", data={"provider": "openai", "key": KEY})
    first = await sealed(scratch_db)

    rotated = Secrets(current=NEW, previous=(OLD,))
    after = await make_client(server(rotated), signed_in=False)
    await with_cookie(after, cookie)
    assert "...cdef" in (await after.get("/keys")).text
    assert await sealed(scratch_db) != first  # sealed again with the new one

    alone = await make_client(server(NEW), signed_in=False)
    await with_cookie(alone, cookie)
    assert "...cdef" in (await alone.get("/keys")).text


async def test_server_key_of_a_secret_that_is_gone_asks_to_type_it_again(
    make_client: Callable[..., Any], people: None
) -> None:
    before = await make_client(server(OLD), signed_in=False)
    cookie = await sign_in(before, OLD)
    await with_cookie(before, cookie)
    await before.post("/keys/add", data={"provider": "openai", "key": KEY})

    after = await make_client(server(NEW), signed_in=False)
    await with_cookie(after, cookie)
    page = (await after.get("/keys")).text
    assert "...cdef" not in page
    assert "Type it again" in page
    assert KEY not in page


async def test_embedded_key_of_the_site_session_survives_the_change(
    make_embedded_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    ann = Principal(
        name="ann", user_id="ann", roles=(ADMINISTRATOR,), session="site-1"
    )
    before: SessionClient = await make_embedded_client(
        config=embedded(OLD), person=ann
    )
    await before.post(
        "/keys/add",
        data={"provider": "openai", "key": KEY},
        headers=EMBEDDED_TOKEN,
    )
    first = await sealed(scratch_db)
    after: SessionClient = await make_embedded_client(
        config=embedded(Secrets(current=NEW, previous=(OLD,))), person=ann
    )
    assert "...cdef" in (await after.get("/keys")).text
    assert await sealed(scratch_db) != first
    alone: SessionClient = await make_embedded_client(
        config=embedded(NEW), person=ann
    )
    assert "...cdef" in (await alone.get("/keys")).text


async def test_embedded_key_of_the_panel_cookie_survives_the_change(
    make_embedded_client: Callable[..., Any],
) -> None:
    ann = Principal(name="ann", user_id="ann", roles=(ADMINISTRATOR,))
    before: SessionClient = await make_embedded_client(
        config=embedded(OLD), person=ann
    )
    await before.post(
        "/keys/add",
        data={"provider": "openai", "key": KEY},
        headers=EMBEDDED_TOKEN,
    )
    cookies = dict(before.cookies.items())
    assert cookies
    after: SessionClient = await make_embedded_client(
        config=embedded(Secrets(current=NEW, previous=(OLD,))), person=ann
    )
    for name, value in cookies.items():
        after.cookies.set(name, value)
    assert "...cdef" in (await after.get("/keys")).text
