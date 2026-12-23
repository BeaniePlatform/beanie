"""Feature tests: in the server mode over HTTPS the session cookie is a `__Host-` cookie (BEANI-988)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import SESSION_COOKIE, login_csrf
from tests.support.admin import SERVER_SECRET, AdminClient, session_cookie_of
from tests.support.process import REPOSITORY
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
HOST_NAME = f"__Host-{SESSION_COOKIE}"


@pytest.fixture
async def panel(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AsyncIterator[tuple[Any, str]]:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    config = AdminConfig(
        run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=True
    )
    made: AdminClient = await make_client(config, signed_in=False)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=made.app),
        base_url="https://testserver",
        headers={"Host": LOCALHOST},
    ) as client:
        done = await client.post(
            "/login",
            data={"username": "root", "password": PASSWORD},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
        assert done.status_code == 303
        yield made.app, done.headers["set-cookie"]


def _value(set_cookie: str) -> str:
    return set_cookie.split(";")[0].split("=", 1)[1]


async def _get(app: Any, jar: str) -> httpx2.Response:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="https://testserver",
        headers={"Host": LOCALHOST, "cookie": jar},
    ) as client:
        return await client.get("/")


def test_the_session_cookie_is_a_host_cookie(
    panel: tuple[Any, str],
) -> None:
    _, header = panel
    parts = [part.strip() for part in header.split(";")]
    assert parts[0].startswith(f"{HOST_NAME}_")
    assert "Secure" in parts
    assert "Path=/" in parts
    assert not any(part.lower().startswith("domain") for part in parts)


async def test_a_cookie_of_the_old_name_from_a_sibling_site_is_not_a_session(
    panel: tuple[Any, str],
) -> None:
    app, header = panel
    value = _value(header)
    # the control: the host cookie opens the panel
    host_name = f"__Host-{session_cookie_of(app)}"
    assert (await _get(app, f"{host_name}={value}")).status_code == 200
    # a sibling plants the value under the plain name: it is not read
    planted = await _get(app, f"{session_cookie_of(app)}={value}")
    assert planted.status_code == 303
    assert planted.headers["location"].startswith("/login")
    # and it cannot shadow the real one, in either order
    for jar in (
        f"{session_cookie_of(app)}=forged; {host_name}={value}",
        f"{host_name}={value}; {session_cookie_of(app)}=forged",
    ):
        assert (await _get(app, jar)).status_code == 200, jar


def test_the_docs_name_the_host_cookie() -> None:
    page = (REPOSITORY / "docs" / "batteries" / "admin-server.md").read_text(
        encoding="utf-8"
    )
    assert f"`{HOST_NAME}_<tag>`" in page
    assert "a cookie of the plain name is not read at all" in page


def test_the_docs_name_the_cookies_a_sibling_can_plant() -> None:
    page = (REPOSITORY / "docs" / "batteries" / "admin-server.md").read_text(
        encoding="utf-8"
    )
    assert "and the same holds with `secure_cookies = false`" in page
    assert (
        "can sign a person out or sign them in under the planted session"
        in page
    )
    assert (
        "`beanie_admin_<port>`, with the port the panel answers on (the name ends in `0` when the server socket has no port, for example a unix socket), so two local panels do not sign each other out. Another local app on the same host can still set a cookie of that name and shadow it, which can only sign a person out"
        in page
    )
    assert (
        "a sibling that plants a cookie `beanie_panel_sid_<tag>` for your host can sign a person out or in"
        in page
    )


def test_the_docs_say_that_the_same_database_name_shares_the_cookie() -> None:
    page = (REPOSITORY / "docs" / "batteries" / "admin-server.md").read_text(
        encoding="utf-8"
    )
    assert "share the cookie name and sign each other out" in page
    assert (
        "Give them a different database name or a different service collection"
        in page
    )
