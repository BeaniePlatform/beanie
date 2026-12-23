"""Feature tests for the local streamable HTTP MCP transport on a real loopback server."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

mcp = pytest.importorskip("mcp")
uvicorn = pytest.importorskip("uvicorn")
server_module = pytest.importorskip("beanie.platform.mcp._server")
transport = pytest.importorskip("mcp.client.streamable_http")


class Order(Document):
    n: int

    class Settings:
        name = "orders"


COUNT = {"collection": "orders", "pipeline": [{"$count": "n"}]}


@asynccontextmanager
async def _running(db: AsyncDatabase[Any]) -> AsyncIterator[str]:
    toolbox = Toolbox(
        DataService(db, Policy(mode=Mode.READ_ONLY), models={"orders": Order})
    )
    app = server_module.http_app(toolbox, host=LOCALHOST)
    port = closed_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host=LOCALHOST, port=port, log_level="error")
    )
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if task.done():
                task.result()
            await asyncio.sleep(0.01)
        yield f"http://{LOCALHOST}:{port}/mcp"
    finally:
        server.should_exit = True
        await task


@asynccontextmanager
async def _session(url: str) -> AsyncIterator[Any]:
    async with (
        httpx2.AsyncClient(timeout=30) as client,
        transport.streamable_http_client(url, http_client=client) as (
            read,
            write,
        ),
        mcp.ClientSession(read, write) as opened,
    ):
        await opened.initialize()
        yield opened


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_http") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_many([{"n": i} for i in range(5)])
        yield db


async def test_client_lists_tools_and_queries_over_http(
    shop: AsyncDatabase[Any],
) -> None:
    async with _running(shop) as url, _session(url) as client:
        listed = await client.list_tools()
        result = await client.call_tool("query", COUNT)
    assert {t.name for t in listed.tools} == {
        "describe",
        "query",
        "saved",
    }
    assert result.is_error is False
    assert result.structured_content["documents"] == [{"n": 5}]


async def test_refusal_over_http_is_readable_error_with_hint(
    shop: AsyncDatabase[Any],
) -> None:
    async with _running(shop) as url, _session(url) as client:
        result = await client.call_tool(
            "query", {"collection": "system.users"}
        )
    assert result.is_error is True
    assert result.structured_content["ok"] is False
    assert "system.users" in result.structured_content["error"]
    assert "List the collections" in result.structured_content["hint"]


async def test_two_clients_share_one_http_server(
    shop: AsyncDatabase[Any],
) -> None:
    async with (
        _running(shop) as url,
        _session(url) as one,
        _session(url) as two,
    ):
        for client in (one, two):
            answer = await client.call_tool("query", COUNT)
            assert answer.structured_content["documents"] == [{"n": 5}]


async def test_concurrent_calls_over_single_http_session(
    shop: AsyncDatabase[Any],
) -> None:
    async with _running(shop) as url, _session(url) as client:
        answers = await asyncio.gather(
            *(client.call_tool("query", COUNT) for _ in range(8))
        )
    assert all(
        a.structured_content["documents"] == [{"n": 5}] for a in answers
    )


async def test_http_session_handles_repeated_calls(
    shop: AsyncDatabase[Any],
) -> None:
    async with _running(shop) as url, _session(url) as client:
        for _ in range(5):
            await client.list_tools()
            answer = await client.call_tool("query", COUNT)
            assert answer.is_error is False


async def test_request_without_session_id_is_answered(
    shop: AsyncDatabase[Any],
) -> None:
    async with _running(shop) as url:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        async with httpx2.AsyncClient() as client:
            response = await client.post(url, json=body, headers=headers)
    assert response.status_code == 200
    assert '"query"' in response.text


async def test_unknown_session_id_is_answered_as_no_session_is_kept(
    shop: AsyncDatabase[Any],
) -> None:
    async with _running(shop) as url:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Mcp-Session-Id": "does-not-exist",
        }
        async with httpx2.AsyncClient() as client:
            response = await client.post(url, json=body, headers=headers)
    assert response.status_code == 200
    assert '"query"' in response.text


async def test_initialize_streams_sse_events_by_default(
    shop: AsyncDatabase[Any],
) -> None:
    async with _running(shop) as url:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        start = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        }
        async with (
            httpx2.AsyncClient() as client,
            client.stream(
                "POST", url, json=start, headers=headers
            ) as response,
        ):
            assert response.status_code == 200
            assert response.headers["content-type"].startswith(
                "text/event-stream"
            )
            assert "mcp-session-id" not in response.headers
            text = "".join([chunk async for chunk in response.aiter_text()])
    assert "event: message" in text
    assert '"serverInfo"' in text


async def test_new_session_starts_cleanly_after_previous_session_closes(
    shop: AsyncDatabase[Any],
) -> None:
    async with _running(shop) as url:
        async with _session(url) as client:
            await client.call_tool("query", COUNT)
        async with _session(url) as again:
            answer = await again.call_tool("query", COUNT)
    assert answer.is_error is False


async def test_foreign_host_header_is_refused(
    shop: AsyncDatabase[Any],
) -> None:
    async with _running(shop) as url:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Host": "evil.example",
        }
        async with httpx2.AsyncClient() as client:
            response = await client.post(
                url,
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                headers=headers,
            )
    assert response.status_code in (400, 403, 421)


async def test_foreign_origin_header_is_refused(
    shop: AsyncDatabase[Any],
) -> None:
    async with _running(shop) as url:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Origin": "http://evil.example",
        }
        async with httpx2.AsyncClient() as client:
            response = await client.post(
                url,
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                headers=headers,
            )
    assert response.status_code in (400, 403)
