"""Feature tests for MCP /health and /ready probes and unauthenticated token rejection."""

from typing import Any, cast

import httpx2
import pytest
from pymongo import AsyncMongoClient, monitoring
from pymongo.asynchronous.database import AsyncDatabase

from beanie._odm.privileges import Privileges
from beanie._probes import Probes
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._router import PrincipalRouter
from beanie.platform.mcp._runtime import Session
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature


class _PingLog(monitoring.CommandListener):
    def __init__(self) -> None:
        self.pings: int = 0

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "ping":
            self.pings += 1

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


async def test_the_session_pings_its_database() -> None:
    log = _PingLog()
    async with scratch_database("mcp_probes", listeners=[log]) as db:
        session = Session(
            db,
            Privileges(),
            cast(Any, MemoryAudit()),
            QueryStore(),
            McpConfig(run=RunMode.LOCAL),
        )
        before = log.pings
        await session.ping()
        assert log.pings > before


async def _probes_app(db: AsyncDatabase[Any]) -> Probes:
    session = Session(
        db,
        Privileges(),
        cast(Any, MemoryAudit()),
        QueryStore(),
        McpConfig(run=RunMode.LOCAL),
    )
    accounts = Accounts(db)
    await accounts._start(indexes=True)

    def _unreachable(principal: Any) -> Any:
        raise AssertionError(f"unexpected principal {principal!r}")

    router = PrincipalRouter(accounts, _unreachable)
    return Probes(router, session.ping, cache_seconds=0)


async def test_the_shared_server_answers_probes_and_refuses_unauthenticated_mcp() -> (
    None
):
    async with scratch_database("mcp_probes_http") as db:
        app = await _probes_app(db)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            health = await client.get("/health")
            ready = await client.get("/ready")
            no_key = await client.get("/mcp")
            empty_key = await client.get(
                "/mcp", headers={"Authorization": "Bearer "}
            )
            unknown_key = await client.get(
                "/mcp",
                headers={"Authorization": "Bearer bmcp_not-a-token"},
            )
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
        assert ready.status_code == 200
        assert ready.json() == {"status": "ok"}
        for rejected in (no_key, empty_key, unknown_key):
            assert rejected.status_code == 401
            assert rejected.headers.get("www-authenticate")
            assert rejected.text.strip()


async def test_ready_returns_503_when_database_ping_fails_while_health_stays_200() -> (
    None
):
    app_name = unique_app_name()
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=app_name
    )
    name = unique_database_name("mcp_probes_fail")
    db = mongo[name]
    try:
        app = await _probes_app(db)
        async with (
            failpoint(
                mongo,
                data={
                    "failCommands": ["ping"],
                    "errorCode": 13,
                    "errmsg": "ping refused",
                },
            ),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            health = await client.get("/health")
            ready = await client.get("/ready")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
        assert ready.status_code == 503
        assert ready.json() == {"status": "unavailable"}
    finally:
        await mongo.drop_database(name)
        await mongo.close()
