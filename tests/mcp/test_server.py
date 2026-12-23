"""Feature tests for the MCP protocol adapter using an in-memory MCP client."""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Order(Document):
    plan: str
    amount: int

    class Settings:
        name = "orders"


mcp = pytest.importorskip("mcp")
server_module = pytest.importorskip("beanie.platform.mcp._server")


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_srv") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_many(
            [
                {"plan": "pro" if i % 2 else "free", "amount": 10 * i}
                for i in range(4)
            ]
        )
        yield db


def _make_server(
    db: AsyncDatabase[Any], mode: Mode = Mode.READ_ONLY, **options: Any
) -> Any:
    toolbox = Toolbox(
        DataService(db, Policy(mode=mode, **options), models={"orders": Order})
    )
    return server_module.build_server(toolbox, name="test", version="1")


async def test_client_sees_read_only_tools_and_annotations(
    shop: AsyncDatabase[Any],
) -> None:
    async with mcp.Client(_make_server(shop)) as client:
        listed = await client.list_tools()
    by_name = {tool.name: tool for tool in listed.tools}
    assert set(by_name) == {"describe", "query", "saved"}
    assert by_name["query"].input_schema["type"] == "object"
    assert by_name["query"].annotations.read_only_hint is True
    assert "Start here" in by_name["describe"].description


async def test_writable_server_marks_change_tool_not_read_only(
    shop: AsyncDatabase[Any],
) -> None:
    async with mcp.Client(_make_server(shop, Mode.FULL)) as client:
        listed = await client.list_tools()
    change = next(t for t in listed.tools if t.name == "change")
    assert change.annotations.read_only_hint is False


async def test_query_returns_structured_and_text_json_results(
    shop: AsyncDatabase[Any],
) -> None:
    async with mcp.Client(_make_server(shop)) as client:
        result = await client.call_tool(
            "query",
            {
                "collection": "orders",
                "pipeline": [
                    {"$group": {"_id": "$plan", "n": {"$sum": 1}}},
                    {"$sort": {"_id": 1}},
                ],
            },
        )
    assert result.is_error is False
    assert result.structured_content["documents"] == [
        {"_id": "free", "n": 2},
        {"_id": "pro", "n": 2},
    ]
    text = json.loads(result.content[0].text)
    assert text["ok"] is True


async def test_refused_query_returns_error_flag_with_reason_and_hint(
    shop: AsyncDatabase[Any],
) -> None:
    async with mcp.Client(_make_server(shop)) as client:
        result = await client.call_tool(
            "query",
            {
                "collection": "orders",
                "pipeline": [{"$match": {"$where": "1"}}],
            },
        )
    assert result.is_error is True
    assert "JavaScript" in result.structured_content["error"]
    assert result.structured_content["hint"]


async def test_unknown_tool_call_returns_error_flag(
    shop: AsyncDatabase[Any],
) -> None:
    async with mcp.Client(_make_server(shop)) as client:
        result = await client.call_tool("drop_database", {})
    assert result.is_error is True
    assert result.structured_content["ok"] is False
    assert "drop_database" in result.structured_content["error"]
    assert "describe" in result.structured_content["hint"]


def test_server_exposes_instructions(shop: AsyncDatabase[Any]) -> None:
    server = _make_server(shop)
    assert server.instructions
    assert "describe" in server.instructions
