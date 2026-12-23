"""A client that calls a tool wrongly gets the reason and the fix, not a fixed phrase."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

mcp = pytest.importorskip("mcp")
server_module = pytest.importorskip("beanie.platform.mcp._server")


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_tool_error") as db:
        yield db


async def test_call_naming_two_sources_returns_the_reason_and_the_fix(
    shop: AsyncDatabase[Any],
) -> None:
    toolbox = Toolbox(
        DataService(shop, Policy(mode=Mode.READ_ONLY), models={})
    )
    server = server_module.build_server(toolbox, name="t", version="1")
    async with mcp.Client(server) as client:
        result = await client.call_tool(
            "query",
            {"collection": "orders", "pipeline": [], "recipe": "top_values"},
        )
    assert result.is_error is True
    assert result.structured_content == {
        "ok": False,
        "error": "query needs exactly one of collection (with pipeline), "
        "code, recipe or saved",
        "hint": "Use 'collection' with 'pipeline' for a query, 'code' for "
        "Beanie or Frame code, 'recipe' with 'args' for a ready-made "
        "question, or 'saved' for a name.",
    }
