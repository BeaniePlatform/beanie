"""Feature tests: a panel mounted in a site is opened and closed by `admin_lifespan` (BEANI-1290)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI

from beanie.platform.access import RunMode
from beanie.platform.admin import AdminConfig, admin_lifespan, create_admin_app
from beanie.platform.admin._principal import Principal
from tests.support.admin import EMBEDDED_SECRET
from tests.support.database import client_is_closed, dsn_with_database
from tests.support.process import REPOSITORY
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature


def _panel(name: str) -> FastAPI:
    return create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        uri=dsn_with_database(name),
        auth=lambda request: Principal(name="ann", user_id="ann"),
    )


async def _visit(site: FastAPI) -> None:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=site),
        base_url=f"http://{LOCALHOST}",
    ) as client:
        first = await client.get("/tools/admin/")
        assert first.status_code == 200


async def _is_closed(panel: FastAPI) -> bool:
    return await client_is_closed(panel.state.admin.client)


async def test_the_host_lifespan_closes_the_connection_of_a_mounted_panel() -> (
    None
):
    panel = _panel("lifespan_closes")

    @asynccontextmanager
    async def lifespan(site: FastAPI) -> Any:
        async with admin_lifespan(panel):
            yield

    site = FastAPI(lifespan=lifespan)
    site.mount("/tools/admin", panel)
    async with LifespanManager(site):
        await _visit(site)
        assert not await _is_closed(panel)
    assert await _is_closed(panel)


async def test_without_it_a_mounted_panel_keeps_its_connection_open() -> None:
    panel = _panel("lifespan_missing")
    site = FastAPI()
    site.mount("/tools/admin", panel)
    async with LifespanManager(site):
        await _visit(site)
    try:
        assert not await _is_closed(panel)
    finally:
        await panel.state.admin.close()


def test_the_docs_show_the_call_in_the_host_lifespan() -> None:
    page = (REPOSITORY / "docs" / "batteries" / "admin-server.md").read_text(
        encoding="utf-8"
    )
    assert "site = FastAPI(lifespan=lambda app: admin_lifespan(panel))" in page
    assert "from beanie.platform.admin import admin_lifespan" in page


async def test_the_lambda_form_of_the_docs_runs_as_written() -> None:
    panel = _panel("lifespan_lambda")
    site = FastAPI(lifespan=lambda app: admin_lifespan(panel))
    site.mount("/tools/admin", panel)
    async with LifespanManager(site):
        await _visit(site)
        assert not await _is_closed(panel)
    assert await _is_closed(panel)
