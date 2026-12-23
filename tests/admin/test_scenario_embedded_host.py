"""A panel mounted in a host site: its session cookie, its end with the host, and the starts the host gets wrong."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from pymongo.asynchronous.database import AsyncDatabase
from starlette.requests import Request

from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AdminSettingsError
from beanie.platform.access import Principal, RunMode
from beanie.platform.admin import (
    AdminConfig,
    admin_lifespan,
    create_admin_app,
    end_panel_session,
)
from beanie.platform.admin.embedded import resolver_from_auth
from tests.support.admin import (
    EMBEDDED_SECRET,
    cookie_from_response,
    panel_cookie_of,
)
from tests.support.database import client_is_closed, dsn_with_database
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.scenario


class Authorizer:
    """The authorizer of a site that says yes or no and lists no roles."""

    def can(self, subject: Any, right: Any, obj: Any = None) -> bool:
        return True

    def is_administrator(self, subject: Any) -> bool:
        return False


class SiteAuth:
    """The `auth` object of a site, as far as the panel looks at it."""

    authorizer = Authorizer()


def _host_request(panel: FastAPI, sid: str) -> Request:
    return Request(
        {
            "type": "http",
            "headers": [
                (b"cookie", f"{panel_cookie_of(panel)}={sid}".encode())
            ],
        }
    )


@asynccontextmanager
async def _site(
    panel: FastAPI, base: str = f"http://{LOCALHOST}"
) -> AsyncIterator[httpx2.AsyncClient]:
    @asynccontextmanager
    async def lifespan(site: FastAPI) -> AsyncIterator[None]:
        async with admin_lifespan(panel):
            yield

    site = FastAPI(lifespan=lifespan)
    site.mount("/admin", panel)
    async with (
        LifespanManager(site),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=site), base_url=base
        ) as browser,
    ):
        yield browser


async def test_adm_41_a_mounted_panel_has_a_scoped_session_the_host_can_end_and_refuses_bad_starts(
    scratch_db: AsyncDatabase[Any],
) -> None:
    uri = dsn_with_database(scratch_db.name)
    config = AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET)
    panel = create_admin_app(
        config,
        uri=uri,
        auth=lambda request: Principal(
            name="ann", user_id="ann", roles=(ADMINISTRATOR,)
        ),
    )
    async with _site(panel) as browser:
        first = await browser.get("/admin/")
        assert first.status_code == 200
        morsel, line = cookie_from_response(first, panel_cookie_of(panel))
        assert morsel is not None
        assert line is not None
        assert "path=/admin" in line.lower()
        sid = morsel.value
        assert (
            await scratch_db["_beanie_admin_panel_sessions"].count_documents(
                {}
            )
            == 1
        )
        again = await browser.get("/admin/")
        assert cookie_from_response(again, panel_cookie_of(panel))[0] is None

        assert (
            await end_panel_session(panel, _host_request(panel, sid)) is True
        )
        assert (
            await scratch_db["_beanie_admin_panel_sessions"].count_documents(
                {}
            )
            == 0
        )
        assert (
            await end_panel_session(panel, _host_request(panel, sid)) is False
        )
        renewed = await browser.get("/admin/")
        replaced = cookie_from_response(renewed, panel_cookie_of(panel))[0]
        assert replaced is not None
        assert replaced.value != sid
    assert await client_is_closed(panel.state.admin.client)

    shared = create_admin_app(
        config,
        uri=uri,
        auth=lambda request: Principal(
            name="ann",
            user_id="ann",
            roles=(ADMINISTRATOR,),
            session="site-session-1",
        ),
    )
    async with _site(shared) as browser:
        answer = await browser.get("/admin/")
        assert answer.status_code == 200
        assert cookie_from_response(answer, panel_cookie_of(shared))[0] is None
        assert panel_cookie_of(shared) not in browser.cookies

    with pytest.raises(AdminSettingsError) as local:
        create_admin_app(
            AdminConfig(run=RunMode.LOCAL, key="k" * 32),
            uri=uri,
            auth=lambda request: Principal(name="ann", user_id="ann"),
        )
    assert str(local.value).startswith('auth= is for run="embedded"')
    with pytest.raises(AdminSettingsError) as bare:
        resolver_from_auth(cast(Any, SiteAuth()))
    assert "does not list its roles" in str(bare.value)
