"""Two panels on one host name share one cookie jar (the browser does not
separate cookies by port): opening one must not sign the other out (S7b-003, S7b-206).

The panels differ by the port in the Host header and in the scope of the
request, so a fix may tell them apart by either. The panel does not read
forwarded host headers, so behind a proxy that shows both panels under one
host and port they share a name by design (as instances of one panel on one
database share the server-mode cookie).
"""

from __future__ import annotations

from typing import Any

import pytest
from asgi_lifespan import LifespanManager
from pymongo.asynchronous.database import AsyncDatabase

from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._security import store_tag
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    open_admin_client,
    open_embedded_client,
)
from tests.support.database import (
    dsn_with_database,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
KEY_ONE = "1" * 32
KEY_TWO = "2" * 32
PORT_ONE = closed_port()
HOST_ONE = f"{LOCALHOST}:{PORT_ONE}"
HOST_TWO = f"{LOCALHOST}:{PORT_ONE + 1}"
FIRST = f"http://{HOST_ONE}"
SECOND = f"http://{HOST_TWO}"
FIRST_SECURE = f"https://{HOST_ONE}"
SECOND_SECURE = f"https://{HOST_TWO}"


def one_browser(first: AdminClient, second: AdminClient) -> None:
    """The second client uses the cookie jar of the first, as two tabs of one
    browser do (a jar is per host name, not per port)."""
    second.cookies.jar = first.cookies.jar


async def make_server_panel(db: AsyncDatabase[Any]) -> None:
    accounts = Accounts(db)
    await accounts._start(indexes=True)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)


async def log_in(client: AdminClient) -> None:
    done = await client.post(
        "/login",
        data={"username": "root", "password": PASSWORD},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert done.status_code == 303


def server_config(*, secure: bool = False) -> AdminConfig:
    return AdminConfig(
        run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=secure
    )


def local_panel(key: str, base_url: str, host: str) -> Any:
    return open_admin_client(
        None,
        AdminConfig(key=key),
        signed_in=False,
        base_url=base_url,
        host=host,
    )


def server_panel(
    db: AsyncDatabase[Any], base_url: str, host: str, *, secure: bool = False
) -> Any:
    return open_admin_client(
        db,
        server_config(secure=secure),
        signed_in=False,
        base_url=base_url,
        host=host,
    )


def expires_a_cookie(response: Any) -> bool:
    return any(
        "max-age=0" in line.lower()
        for line in response.headers.get_list("set-cookie")
    )


async def test_two_local_panels_do_not_sign_each_other_out() -> None:
    async with (
        local_panel(KEY_ONE, FIRST, HOST_ONE) as one,
        local_panel(KEY_TWO, SECOND, HOST_TWO) as two,
    ):
        one_browser(one, two)
        assert (await one.get(f"/?key={KEY_ONE}")).status_code == 303
        assert (await one.get("/")).status_code == 200
        assert (await two.get(f"/?key={KEY_TWO}")).status_code == 303
        assert (await two.get("/")).status_code == 200
        back = await one.get("/")
        assert back.status_code == 200, back.text[:200]
        assert (await two.get("/")).status_code == 200


async def test_a_local_panel_does_not_take_the_cookie_of_the_other() -> None:
    async with (
        local_panel(KEY_ONE, FIRST, HOST_ONE) as one,
        local_panel(KEY_TWO, SECOND, HOST_TWO) as two,
    ):
        one_browser(one, two)
        await one.get(f"/?key={KEY_ONE}")
        stranger = await two.get("/")
        assert stranger.status_code == 401
        assert not expires_a_cookie(stranger)
        assert (await one.get("/")).status_code == 200


async def test_two_server_panels_of_two_databases_do_not_sign_each_other_out(
    scratch_db: AsyncDatabase[Any],
) -> None:
    async with scratch_database("admin") as other_db:
        await make_server_panel(scratch_db)
        await make_server_panel(other_db)
        async with (
            server_panel(scratch_db, FIRST, HOST_ONE) as one,
            server_panel(other_db, SECOND, HOST_TWO) as two,
        ):
            one_browser(one, two)
            await log_in(one)
            assert (await one.get("/")).status_code == 200
            # the second panel does not know the first one's session: it asks
            # for a login but must not delete the cookie of the first panel
            stranger = await two.get("/")
            assert stranger.status_code == 303
            assert not expires_a_cookie(stranger)
            back = await one.get("/")
            assert back.status_code == 200, back.headers.get("location")
            await log_in(two)
            assert (await two.get("/")).status_code == 200
            assert (await one.get("/")).status_code == 200


async def test_the_logout_of_one_server_panel_keeps_the_other_in(
    scratch_db: AsyncDatabase[Any],
) -> None:
    async with scratch_database("admin") as other_db:
        await make_server_panel(scratch_db)
        await make_server_panel(other_db)
        async with (
            server_panel(scratch_db, FIRST, HOST_ONE) as one,
            server_panel(other_db, SECOND, HOST_TWO) as two,
        ):
            one_browser(one, two)
            await log_in(one)
            token = csrf_from_html((await one.get("/")).text)
            await log_in(two)
            out = await one.post("/logout", headers={"x-csrf-token": token})
            assert out.status_code == 303
            assert (await one.get("/")).status_code == 303
            assert (await two.get("/")).status_code == 200


async def test_two_secure_server_panels_of_two_databases_keep_both_logins(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """With secure cookies the name is a `__Host-` one at the root of the
    site; it must still tell the two panels apart."""
    async with scratch_database("admin") as other_db:
        await make_server_panel(scratch_db)
        await make_server_panel(other_db)
        async with (
            server_panel(
                scratch_db, FIRST_SECURE, HOST_ONE, secure=True
            ) as one,
            server_panel(
                other_db, SECOND_SECURE, HOST_TWO, secure=True
            ) as two,
        ):
            one_browser(one, two)
            await log_in(one)
            await log_in(two)
            assert (await one.get("/")).status_code == 200
            assert (await two.get("/")).status_code == 200


async def test_two_server_panels_of_one_database_share_the_login(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """Instances of one panel on one database (machines behind a balancer) keep
    sharing the session: the fix must not give each its own cookie."""
    await make_server_panel(scratch_db)
    async with (
        server_panel(scratch_db, FIRST, HOST_ONE) as one,
        server_panel(scratch_db, SECOND, HOST_TWO) as two,
    ):
        one_browser(one, two)
        await log_in(one)
        assert (await two.get("/")).status_code == 200


async def test_two_embedded_panels_keep_their_own_session(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """Both name their cookie `beanie_panel_sid`: the second takes the cookie
    of the first, finds no such session and starts another one, so the page
    of the first tab holds a token of a session that is gone."""
    async with (
        scratch_database("admin") as other_db,
        open_embedded_client(scratch_db, base_url=FIRST, host=HOST_ONE) as one,
        open_embedded_client(other_db, base_url=SECOND, host=HOST_TWO) as two,
    ):
        one_browser(one, two)
        before = csrf_from_html((await one.get("/")).text)
        await two.get("/")
        after = csrf_from_html((await one.get("/")).text)
        assert after == before


async def test_the_cookie_tag_follows_the_given_database_name_not_the_uri() -> (
    None
):
    """`database_name=` wins over the database of `uri=`, and with `uri=` that
    names no database it still gives the tag; the same before and after the
    first connect."""
    name = unique_database_name("tag")
    expected = store_tag(name, AdminConfig(key=KEY_ONE).service_collection)
    for uri in (
        dsn_with_database(unique_database_name("other")),
        server_dsn(),
    ):
        app = create_admin_app(
            AdminConfig(key=KEY_ONE), uri=uri, database_name=name
        )
        assert app.state.admin.cookie_tag() == expected
        async with LifespanManager(app):
            await app.state.admin.ensure(None)
            assert app.state.admin.connected_name() == name
            assert app.state.admin.cookie_tag() == expected


async def test_the_cookie_tag_follows_the_database_of_the_uri_when_no_name_is_given() -> (
    None
):
    name = unique_database_name("tag")
    app = create_admin_app(
        AdminConfig(key=KEY_ONE), uri=dsn_with_database(name)
    )
    expected = store_tag(name, AdminConfig(key=KEY_ONE).service_collection)
    assert app.state.admin.cookie_tag() == expected
    async with LifespanManager(app):
        await app.state.admin.ensure(None)
        assert app.state.admin.cookie_tag() == expected
