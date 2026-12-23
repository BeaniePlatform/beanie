"""Feature tests for the admin ASGI app: startup, health, status, unreachable DB, and error handling."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Callable
from typing import Any
from urllib.parse import urlunsplit

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.access import Mode, RunMode
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._assistant_pages import add_assistant_routes
from beanie.platform.admin._notebook_setup import assistant_installer
from tests.support.admin import KEY, SERVER_SECRET
from tests.support.database import init_on, unique_database_name
from tests.support.servers import LOCALHOST, closed_dsn

pytestmark = pytest.mark.feature


class CustomersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (
    CustomersRow,
    OrdersRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


async def _get_opened(
    app: Any, path: str = "/", host: str = LOCALHOST
) -> httpx2.Response:
    async with (
        LifespanManager(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=f"http://{host}",
            headers={"Cookie": f"beanie_admin_0={KEY}"},
        ) as client,
    ):
        return await client.get(path)


async def test_health_answers_without_a_key(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client(signed_in=False)
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_start_page_shows_database_collections_and_session_chip(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["orders"].insert_one({"n": 1})
    await scratch_db["customers"].insert_one({"n": 1})
    client = await make_client()
    response = await client.get("/")
    assert response.status_code == 200
    html = response.text
    assert scratch_db.name in html
    assert "orders" in html
    assert "customers" in html
    assert "local session" in html
    assert "full access" in html
    assert 'title="local session' in html
    assert '<span class="session-text">local session' in html


async def test_mode_is_named_on_the_page(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client(AdminConfig(key=KEY, mode=Mode.READ_ONLY))
    assert "read only" in (await client.get("/")).text


async def test_service_collection_is_never_listed(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["orders"].insert_one({"n": 1})
    await scratch_db["_beanie_admin"].insert_one({"n": 1})
    client = await make_client()
    html = (await client.get("/")).text
    assert "orders" in html
    assert "/c/_beanie_admin" not in html
    assert 'href="/c/orders"' in html


async def test_empty_database_says_no_collections_yet(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client(models=())
    assert "no collections yet" in (await client.get("/")).text


async def test_a_model_with_no_document_yet_is_listed_and_opens(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    page = (await client.get("/")).text
    assert 'href="/c/orders"' in page
    assert "no collections yet" not in page
    assert (await client.get("/c/orders")).status_code == 200


class Bold(Document):
    n: int = 0

    class Settings:
        name = "<b>bold</b>"


async def test_collection_names_are_escaped_in_html(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    name = "<b>bold</b>"
    await init_on(scratch_db, Bold, skip_indexes=True)
    await scratch_db[name].insert_one({"n": 1})
    client = await make_client(models=[Bold])
    html = (await client.get("/")).text
    assert "<b>bold</b>" not in html
    assert "&lt;b&gt;bold&lt;/b&gt;" in html


async def test_status_endpoint_reports_connection_database_and_mode(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    body = (await client.get("/api/v1/status")).json()
    assert body["connected"] is True
    assert body["database"] == scratch_db.name
    assert body["mode"] == "full"


async def test_unreachable_database_renders_page_and_returns_503_status() -> (
    None
):
    db_name = unique_database_name("unreachable")
    app = create_admin_app(
        AdminConfig(key=KEY, connect_timeout_ms=200),
        uri=closed_dsn(db_name, timeout_ms=200),
        database_name=db_name,
    )
    async with (
        LifespanManager(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=f"http://{LOCALHOST}",
            headers={"Cookie": f"beanie_admin_0={KEY}"},
        ) as client,
    ):
        page = await client.get("/")
        status = await client.get("/api/v1/status")
    assert page.status_code == 200
    assert "cannot be reached" in page.text
    assert "Try again" in page.text
    assert status.status_code == 503
    assert status.json()["connected"] is False


@contextlib.asynccontextmanager
async def _silent_server() -> AsyncIterator[int]:
    """TCP server that accepts connections and never replies, forcing connect timeouts."""
    held: list[asyncio.StreamWriter] = []

    async def hold(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        held.append(writer)
        await reader.read()

    server = await asyncio.start_server(hold, LOCALHOST, 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        for writer in held:
            writer.close()
        for writer in held:
            await writer.wait_closed()
        await server.wait_closed()


async def test_concurrent_requests_to_dead_database_coalesce_timeout() -> None:
    async with _silent_server() as port:
        config = AdminConfig(key=KEY, connect_timeout_ms=700)
        db_name = unique_database_name("silent")
        app = create_admin_app(
            config,
            uri=urlunsplit(
                (
                    "mongodb",
                    f"{LOCALHOST}:{port}",
                    "/",
                    "directConnection=true",
                    "",
                )
            ),
            database_name=db_name,
        )
        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url=f"http://{LOCALHOST}",
                headers={"Cookie": f"beanie_admin_0={KEY}"},
            ) as client,
        ):
            started = time.monotonic()
            answers = await asyncio.gather(
                *(client.get("/api/v1/status") for _ in range(6))
            )
            took = time.monotonic() - started
    assert [a.status_code for a in answers] == [503] * 6
    assert all(a.json()["connected"] is False for a in answers)
    assert took < 2.0, took


async def test_api_documentation_pages_do_not_exist(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await client.get(path)).status_code == 404


async def test_unexpected_crash_hides_cause_and_keeps_security_headers(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()

    @client.app.get("/boom")
    def boom() -> None:
        raise RuntimeError("secret internal detail")

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(
            app=client.app, raise_app_exceptions=False
        ),
        base_url="http://testserver",
        headers=client.headers,
    ) as quiet:
        response = await quiet.get("/boom")
    assert response.status_code == 500
    assert "secret internal detail" not in response.text
    assert "content-security-policy" in response.headers
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("path", ["/", "/api/v1/status"])
async def test_pages_are_never_cached(
    make_client: Callable[..., Any], path: str
) -> None:
    client = await make_client()
    assert (await client.get(path)).headers["cache-control"] == "no-store"


def test_allowed_hosts_depend_on_run_mode_and_override() -> None:
    assert AdminConfig(key=KEY).hosts() == ()
    assert AdminConfig(run=RunMode.SERVER, secret=SERVER_SECRET).hosts() == ()
    own = AdminConfig(key=KEY, allowed_hosts=("panel.example",))
    assert own.hosts() == ("panel.example",)


async def test_local_panel_refuses_non_loopback_host_header() -> None:
    local = create_admin_app(AdminConfig(key=KEY))
    assert (await _get_opened(local, host="evil.example")).status_code == 421
    assert (await _get_opened(local, host="127.0.0.2")).status_code != 421
    named = create_admin_app(
        AdminConfig(key=KEY, allowed_hosts=("panel.example",))
    )
    assert (await _get_opened(named, host="panel.example")).status_code != 421
    assert (await _get_opened(named, host=LOCALHOST)).status_code == 421


def test_assistant_installer_returns_assistant_route_registrar() -> None:
    assert assistant_installer() is add_assistant_routes


async def test_panel_without_database_explains_in_page() -> None:
    page = await _get_opened(create_admin_app(AdminConfig(key=KEY)))
    assert "The database cannot be reached" in page.text
    assert "no database was given" in page.text


@pytest.mark.parametrize(
    "path", ["/static/a%00b.css", "/static/%2e%2e/app.py"]
)
async def test_invalid_static_path_is_404(
    make_client: Callable[..., Any], path: str
) -> None:
    client = await make_client()
    assert (await client.get(path)).status_code == 404
