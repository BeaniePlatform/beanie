"""Feature tests for MCP server runtime: policy building, session setup, audit trace, probes, and stdio."""

import asyncio
import contextlib
import logging
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlunsplit

import httpx2
import pytest
from click.testing import CliRunner

from beanie import Document
from beanie._modes import Mode
from beanie._probes import Probes
from beanie._rights_patterns import Name, Prefix
from beanie.exceptions import PolicySettingsError
from beanie.executors.cli import cli
from beanie.platform.access import RunMode
from beanie.platform.access._connect import uses_credentials
from beanie.platform.mcp import McpConfig, open_session
from beanie.platform.mcp._runtime import (
    open_toolbox,
    serve_http,
    server_router,
)
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    server_dsn,
)
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

mcp = pytest.importorskip("mcp")
stdio = pytest.importorskip("mcp.client.stdio")
server_module = pytest.importorskip("beanie.platform.mcp._server")


class Gadget(Document):
    name: str


def test_policy_inherits_limits_and_collection_rules_from_config() -> None:
    config = McpConfig(
        mode=Mode.NO_DELETE,
        exclude_names=("audit",),
        select_names=("orders", "customers"),
        max_limit=50,
        default_limit=10,
        max_time_ms=2000,
        max_scan_docs=1000,
    )
    policy = config.to_policy()
    assert policy.mode is Mode.NO_DELETE
    assert Name("audit") in policy.collections_deny
    assert Prefix("system.") in policy.collections_deny
    assert policy.collections_allow == (Name("orders"), Name("customers"))
    assert (policy.max_limit, policy.default_limit) == (50, 10)
    assert policy.max_scan_docs == 1000


def test_default_policy_is_read_only() -> None:
    assert McpConfig().to_policy().mode is Mode.READ_ONLY


def test_default_limit_above_max_limit_raises_access_error() -> None:
    with pytest.raises(PolicySettingsError, match="cannot exceed") as caught:
        McpConfig(default_limit=500, max_limit=10).to_policy()
    assert caught.value.beanie_hint


def test_three_character_service_collection_is_denied_in_policy() -> None:
    config = McpConfig(service_collection="abc")
    assert Prefix("abc") in config.to_policy().collections_deny


async def test_cli_serves_mcp_over_stdio(tmp_path: Path) -> None:
    (tmp_path / "stdio_models.py").write_text(
        "from beanie import Document\n\n\n"
        "class Order(Document):\n"
        "    n: int = 0\n\n"
        "    class Settings:\n"
        '        name = "orders"\n',
        encoding="utf-8",
    )
    async with scratch_database("mcp_stdio") as db:
        await db["orders"].insert_many([{"n": 1}, {"n": 2}, {"n": 3}])
        parameters = mcp.StdioServerParameters(
            command=sys.executable,
            args=[
                "-c",
                "from beanie.executors.cli import cli; cli()",
                "--root",
                str(tmp_path),
                "mcp",
                "--models",
                "stdio_models",
                "--database",
                db.name,
            ],
            env={"BEANIE_URI": server_dsn()},
        )
        async with (
            stdio.stdio_client(parameters) as (read, write),
            mcp.ClientSession(read, write) as session,
        ):
            await session.initialize()
            listed = await session.list_tools()
            assert {t.name for t in listed.tools} == {
                "describe",
                "query",
                "saved",
            }
            result = await session.call_tool(
                "query",
                {"collection": "orders", "pipeline": [{"$count": "n"}]},
            )
    assert result.is_error is False
    assert result.structured_content["documents"] == [{"n": 3}]


def test_cli_requires_connection_string(monkeypatch: Any) -> None:
    for name in ("BEANIE_URI", "BEANIE_MONGODB_URI", "MONGODB_URI"):
        monkeypatch.delenv(name, raising=False)
    result = CliRunner().invoke(cli, ["mcp"])
    assert result.exit_code != 0
    assert "connection string" in result.output


async def test_open_toolbox_writes_audit_trace_to_stderr(
    capfd: pytest.CaptureFixture[str],
) -> None:
    logging.getLogger("beanie.audit").handlers.clear()
    async with scratch_database("mcp_audit") as db:
        await init_on(db, Gadget, skip_indexes=True)
        async with open_toolbox(
            server_dsn(), db.name, McpConfig(), models=[Gadget]
        ) as toolbox:
            await toolbox.call(
                "query",
                {
                    "collection": Gadget.get_pymongo_collection().name,
                    "pipeline": [{"$count": "n"}],
                },
            )
    assert '"operation": "aggregate"' in capfd.readouterr().err


@pytest.mark.parametrize(
    "parts, expected",
    [
        (("mongodb", "user:pw@db.example", "/app", "", ""), True),
        (("mongodb", "db.example", "/app", "", ""), False),
        (
            (
                "mongodb",
                "db.example",
                "/app",
                "authMechanism=MONGODB-X509",
                "",
            ),
            True,
        ),
        (("mongodb+srv", "u:p@cluster.example", "/app", "", ""), True),
    ],
)
def test_uses_credentials_detects_auth_in_uri(
    parts: tuple[str, str, str, str, str], expected: bool
) -> None:
    assert uses_credentials(urlunsplit(parts)) is expected


async def test_open_session_uses_initialized_models_without_creating_indexes() -> (
    None
):
    async with init(
        Gadget, skip_indexes=True, skip_search_indexes=True
    ) as bound:
        collection_name = Gadget.get_pymongo_collection().name
        await bound.database[collection_name].insert_one({"name": "a"})
        async with open_session(
            server_dsn(),
            bound.name,
            McpConfig(),
            models=[Gadget],
        ) as session:
            assert list(session.models) == ["Gadget"]
            assert Gadget.get_pymongo_collection().name == collection_name
        indexes = await bound.database[collection_name].index_information()
    assert list(indexes) == ["_id_"]


async def test_probes_expose_health_and_ready_in_front_of_http_apps() -> None:
    async with (
        scratch_database("mcp_probe") as db,
        open_session(server_dsn(), db.name, McpConfig()) as session,
    ):
        local_app: Any = Probes(
            server_module.http_app(session.local_toolbox(), host=LOCALHOST),
            session.ping,
        )
        shared_app: Any = Probes(
            server_router(session, McpConfig(run=RunMode.SERVER), LOCALHOST),
            session.ping,
        )
        for app in (local_app, shared_app):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="http://test",
            ) as client:
                health = await client.get("/health")
                ready = await client.get("/ready")
            assert health.status_code == 200
            assert ready.status_code == 200


async def test_local_http_server_answers_a_call_without_initialize_and_health() -> (
    None
):
    port = closed_port()
    async with (
        scratch_database("mcp_serve_http") as db,
        open_session(server_dsn(), db.name, McpConfig()) as session,
    ):
        task = asyncio.create_task(
            serve_http(
                session.local_toolbox(), LOCALHOST, port, ping=session.ping
            )
        )
        base = f"http://{LOCALHOST}:{port}"
        try:
            async with httpx2.AsyncClient() as client:
                for _ in range(500):
                    if task.done():
                        task.result()
                    try:
                        health = await client.get(f"{base}/health")
                        break
                    except httpx2.ConnectError:
                        await asyncio.sleep(0.02)
                listing = await client.post(
                    f"{base}/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                    },
                )
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    assert health.status_code == 200
    assert listing.status_code == 200
    assert '"query"' in listing.text
