"""Feature tests for MCP HTTP allowed_hosts transport security and docs accuracy."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._odm.privileges import probe
from beanie._probes import Probes
from beanie._rights import Right
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import Session, server_router
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database, server_dsn
from tests.support.process import REPOSITORY
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

uvicorn = pytest.importorskip("uvicorn")
server_module = pytest.importorskip("beanie.platform.mcp._server")

ALL_INTERFACES = "0.0.0.0"  # bind address tested via server_router


class CatalogItem(Document):
    sku: str

    class Settings:
        name = "catalog_items"


COUNT_CALL = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {
        "name": "query",
        "arguments": {
            "collection": "catalog_items",
            "pipeline": [{"$count": "n"}],
        },
    },
}

LIST_TOOLS_CALL = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/list",
}

MCP_HEADERS = {
    "content-type": "application/json",
    "accept": "application/json, text/event-stream",
}


def _parse_sse_result(body: str) -> dict[str, Any]:
    for line in body.splitlines():
        if line.startswith("data: "):
            payload = json.loads(line.removeprefix("data: "))
            if "result" in payload:
                return payload["result"]
    parsed = json.loads(body)
    return parsed["result"]


@asynccontextmanager
async def _serve(app: Any) -> AsyncIterator[int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((LOCALHOST, 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host=LOCALHOST, port=port, log_level="error")
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if task.done():
                task.result()
            await asyncio.sleep(0.01)
        yield port
    finally:
        server.should_exit = True
        await task
        sock.close()


@pytest.fixture
async def catalog_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_allowed_hosts") as db:
        await init_on(db, CatalogItem, skip_indexes=True)
        await db["catalog_items"].insert_many(
            [{"sku": f"sku-{i}"} for i in range(3)]
        )
        yield db


def _local_toolbox(db: AsyncDatabase[Any]) -> Toolbox:
    return Toolbox(
        DataService(
            db,
            Policy(mode=Mode.READ_ONLY),
            models={"catalog_items": CatalogItem},
        )
    )


async def _server_session(
    db: AsyncDatabase[Any], allowed_hosts: tuple[str, ...] | None
) -> tuple[Session, McpConfig, str]:
    config = McpConfig(
        run=RunMode.SERVER,
        mode=Mode.FULL,
        allowed_hosts=allowed_hosts,
    )
    session = Session(
        db,
        await probe(db, strict=False),
        MemoryAudit(),
        QueryStore(),
        config,
        models=(CatalogItem,),
    )
    await session.accounts._start(indexes=True)
    reader = AccessRole(
        name="reader",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    await session.accounts.create_role(reader)
    await session.accounts.create_user("ann", ["reader"])
    secret, _ = await session.accounts.create_token("ann", "proxy-client")
    return session, config, secret


async def test_local_http_without_allowed_hosts_keeps_loopback_protection(
    catalog_db: AsyncDatabase[Any],
) -> None:
    app = server_module.http_app(
        _local_toolbox(catalog_db), host=LOCALHOST, allowed_hosts=()
    )
    async with _serve(app) as port, httpx2.AsyncClient(timeout=15) as client:
        url = f"http://{LOCALHOST}:{port}/mcp"

        ok = await client.post(url, json=COUNT_CALL, headers=MCP_HEADERS)
        assert ok.status_code == 200
        assert _parse_sse_result(ok.text)["structuredContent"][
            "documents"
        ] == [{"n": 3}]

        bad_host = await client.post(
            url,
            json=COUNT_CALL,
            headers={**MCP_HEADERS, "host": "evil.example.com"},
        )
        assert bad_host.status_code == 421
        assert "Invalid Host header" in bad_host.text

        bad_origin = await client.post(
            url,
            json=COUNT_CALL,
            headers={**MCP_HEADERS, "origin": "https://evil.example.com"},
        )
        assert bad_origin.status_code == 403
        assert "Invalid Origin header" in bad_origin.text


async def test_local_http_with_allowed_hosts_accepts_proxy_host_and_origin(
    catalog_db: AsyncDatabase[Any],
) -> None:
    app = server_module.http_app(
        _local_toolbox(catalog_db),
        host=LOCALHOST,
        allowed_hosts=("mcp.example.com",),
    )
    async with _serve(app) as port, httpx2.AsyncClient(timeout=15) as client:
        url = f"http://{LOCALHOST}:{port}/mcp"

        bare = await client.post(
            url,
            json=COUNT_CALL,
            headers={**MCP_HEADERS, "host": "mcp.example.com"},
        )
        assert bare.status_code == 200
        assert _parse_sse_result(bare.text)["structuredContent"][
            "documents"
        ] == [{"n": 3}]

        with_port = await client.post(
            url,
            json=COUNT_CALL,
            headers={**MCP_HEADERS, "host": "mcp.example.com:443"},
        )
        assert with_port.status_code == 200

        uppercase_headers = await client.post(
            url,
            json=COUNT_CALL,
            headers={
                **MCP_HEADERS,
                "host": "MCP.Example.COM",
                "origin": "https://MCP.Example.COM",
            },
        )
        assert uppercase_headers.status_code == 200

        with_https_origin = await client.post(
            url,
            json=COUNT_CALL,
            headers={
                **MCP_HEADERS,
                "host": "mcp.example.com",
                "origin": "https://mcp.example.com",
            },
        )
        assert with_https_origin.status_code == 200

        with_http_port_origin = await client.post(
            url,
            json=COUNT_CALL,
            headers={
                **MCP_HEADERS,
                "host": "mcp.example.com:8765",
                "origin": "http://mcp.example.com:8765",
            },
        )
        assert with_http_port_origin.status_code == 200

        wrong_host = await client.post(
            url,
            json=COUNT_CALL,
            headers={**MCP_HEADERS, "host": "evil.example.com"},
        )
        assert wrong_host.status_code == 421
        assert "Invalid Host header" in wrong_host.text

        wrong_origin = await client.post(
            url,
            json=COUNT_CALL,
            headers={
                **MCP_HEADERS,
                "host": "mcp.example.com",
                "origin": "https://evil.example.com",
            },
        )
        assert wrong_origin.status_code == 403
        assert "Invalid Origin header" in wrong_origin.text

        unlisted_loopback = await client.post(
            url,
            json=COUNT_CALL,
            headers=MCP_HEADERS,
        )
        assert unlisted_loopback.status_code == 421
        assert "Invalid Host header" in unlisted_loopback.text


@pytest.mark.parametrize("bind_host", [LOCALHOST, ALL_INTERFACES])
async def test_server_router_enforces_allowed_hosts_for_loopback_and_all_interfaces(
    catalog_db: AsyncDatabase[Any], bind_host: str
) -> None:
    session, config, secret = await _server_session(
        catalog_db, allowed_hosts=("mcp.example.com",)
    )
    app = Probes(server_router(session, config, bind_host), session.ping)
    auth_headers = {**MCP_HEADERS, "authorization": f"Bearer {secret}"}
    async with _serve(app) as port, httpx2.AsyncClient(timeout=15) as client:
        url = f"http://{LOCALHOST}:{port}/mcp"

        ok = await client.post(
            url,
            json=COUNT_CALL,
            headers={
                **auth_headers,
                "host": "mcp.example.com",
                "origin": "https://mcp.example.com",
            },
        )
        assert ok.status_code == 200
        assert _parse_sse_result(ok.text)["structuredContent"][
            "documents"
        ] == [{"n": 3}]

        bad_host = await client.post(
            url,
            json=COUNT_CALL,
            headers={**auth_headers, "host": "evil.example.com"},
        )
        assert bad_host.status_code == 421
        assert "Invalid Host header" in bad_host.text

        bad_origin = await client.post(
            url,
            json=COUNT_CALL,
            headers={
                **auth_headers,
                "host": "mcp.example.com",
                "origin": "https://evil.example.com",
            },
        )
        assert bad_origin.status_code == 403
        assert "Invalid Origin header" in bad_origin.text


async def test_server_router_without_allowed_hosts_matches_bind_host_defaults(
    catalog_db: AsyncDatabase[Any],
) -> None:
    session, config, secret = await _server_session(
        catalog_db, allowed_hosts=None
    )
    auth_headers = {**MCP_HEADERS, "authorization": f"Bearer {secret}"}

    loopback_app = Probes(
        server_router(session, config, LOCALHOST), session.ping
    )
    async with (
        _serve(loopback_app) as port,
        httpx2.AsyncClient(timeout=15) as client,
    ):
        url = f"http://{LOCALHOST}:{port}/mcp"
        ok = await client.post(url, json=COUNT_CALL, headers=auth_headers)
        assert ok.status_code == 200
        bad_host = await client.post(
            url,
            json=COUNT_CALL,
            headers={**auth_headers, "host": "evil.example.com"},
        )
        assert bad_host.status_code == 421
        assert "Invalid Host header" in bad_host.text
        bad_origin = await client.post(
            url,
            json=COUNT_CALL,
            headers={**auth_headers, "origin": "https://evil.example.com"},
        )
        assert bad_origin.status_code == 403
        assert "Invalid Origin header" in bad_origin.text

    open_app = Probes(
        server_router(session, config, ALL_INTERFACES), session.ping
    )
    async with (
        _serve(open_app) as port,
        httpx2.AsyncClient(timeout=15) as client,
    ):
        url = f"http://{LOCALHOST}:{port}/mcp"
        any_host = await client.post(
            url,
            json=COUNT_CALL,
            headers={**auth_headers, "host": "any.example.com"},
        )
        assert any_host.status_code == 200


async def test_allowed_hosts_normalizes_case_and_ipv6_hosts_and_origins(
    catalog_db: AsyncDatabase[Any],
) -> None:
    app = server_module.http_app(
        _local_toolbox(catalog_db),
        host=LOCALHOST,
        allowed_hosts=(
            "MCP.Example.COM",
            "mcp.example.com",
            "2001:db8::1",
            "proxy.example.com:8443",
        ),
    )
    async with _serve(app) as port, httpx2.AsyncClient(timeout=15) as client:
        url = f"http://{LOCALHOST}:{port}/mcp"

        for host in (
            "mcp.example.com",
            "MCP.Example.COM",
            "[2001:db8::1]",
            f"[2001:db8::1]:{port}",
            "proxy.example.com:8443",
        ):
            ok = await client.post(
                url,
                json=COUNT_CALL,
                headers={**MCP_HEADERS, "host": host},
            )
            assert ok.status_code == 200, host

        for host, origin in (
            ("mcp.example.com", "https://mcp.example.com"),
            ("MCP.Example.COM", "https://MCP.Example.COM"),
            ("[2001:db8::1]", "https://[2001:db8::1]"),
            (f"[2001:db8::1]:{port}", f"http://[2001:db8::1]:{port}"),
        ):
            origin_ok = await client.post(
                url,
                json=COUNT_CALL,
                headers={**MCP_HEADERS, "host": host, "origin": origin},
            )
            assert origin_ok.status_code == 200, (host, origin)

        refused_host = await client.post(
            url,
            json=COUNT_CALL,
            headers={**MCP_HEADERS, "host": "other.example.com"},
        )
        assert refused_host.status_code == 421
        assert "Invalid Host header" in refused_host.text

        refused_ipv6_origin = await client.post(
            url,
            json=COUNT_CALL,
            headers={
                **MCP_HEADERS,
                "host": "[2001:db8::1]",
                "origin": "https://[2001:db8::2]",
            },
        )
        assert refused_ipv6_origin.status_code == 403
        assert "Invalid Origin header" in refused_ipv6_origin.text


async def test_cli_local_http_wires_allowed_hosts_end_to_end(
    catalog_db: AsyncDatabase[Any], tmp_path: Path
) -> None:
    (tmp_path / "cli_catalog_models.py").write_text(
        "from beanie import Document\n\n"
        "class CliCatalogItem(Document):\n"
        "    sku: str\n"
        "    class Settings:\n"
        '        name = "catalog_items"\n',
        encoding="utf-8",
    )
    port = closed_port()
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    base = f"http://{LOCALHOST}:{port}"
    with subprocess.Popen(
        [
            sys.executable,
            "-m",
            "beanie.executors.cli",
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            catalog_db.name,
            "--models",
            "cli_catalog_models",
            "--transport",
            "http",
            "--host",
            LOCALHOST,
            "--port",
            str(port),
            "--allowed-hosts",
            "mcp.example.com",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    ) as proc:
        try:
            async with httpx2.AsyncClient(timeout=15) as client:
                for _ in range(250):
                    if proc.poll() is not None:
                        _, err = proc.communicate(timeout=5)
                        pytest.fail(
                            f"beanie mcp exited early ({proc.returncode}): {err}"
                        )
                    try:
                        health = await client.get(f"{base}/health")
                        if health.status_code == 200:
                            break
                    except httpx2.ConnectError:
                        await asyncio.sleep(0.05)
                else:
                    pytest.fail("beanie mcp did not answer /health in time")

                ok = await client.post(
                    f"{base}/mcp",
                    json=LIST_TOOLS_CALL,
                    headers={
                        **MCP_HEADERS,
                        "host": "mcp.example.com",
                        "origin": "https://mcp.example.com",
                    },
                )
                assert ok.status_code == 200
                assert '"query"' in ok.text

                bad_host = await client.post(
                    f"{base}/mcp",
                    json=LIST_TOOLS_CALL,
                    headers={**MCP_HEADERS, "host": "evil.example.com"},
                )
                assert bad_host.status_code == 421
                assert "Invalid Host header" in bad_host.text

                bad_origin = await client.post(
                    f"{base}/mcp",
                    json=LIST_TOOLS_CALL,
                    headers={
                        **MCP_HEADERS,
                        "host": "mcp.example.com",
                        "origin": "https://evil.example.com",
                    },
                )
                assert bad_origin.status_code == 403
                assert "Invalid Origin header" in bad_origin.text
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def test_mcp_docs_accuracy_and_allowed_hosts_documented() -> None:
    mcp_doc = (REPOSITORY / "docs/batteries/mcp-server.md").read_text(
        encoding="utf-8"
    )
    assert "lowered by the server mode" not in mcp_doc
    assert "the mode of the server" not in mcp_doc
    assert "--allowed-hosts" in mcp_doc
    assert "allow_hosts" in mcp_doc
