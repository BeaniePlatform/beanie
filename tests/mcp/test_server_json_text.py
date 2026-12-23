"""The text of a tool result and a resource is strict JSON and equals the structured result."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, NoReturn

import pytest
from bson import Binary, Decimal128, ObjectId
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

mcp = pytest.importorskip("mcp")
server_module = pytest.importorskip("beanie.platform.mcp._server")


def _refuse(constant: str) -> NoReturn:
    raise AssertionError(f"not JSON: {constant}")


class Reading(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "readings"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_json") as db:
        await init_on(db, Reading, skip_indexes=True)
        await db["readings"].insert_one(
            {
                "nan": float("nan"),
                "inf": float("inf"),
                "low": float("-inf"),
                "price": Decimal128("1.50"),
                "blob": Binary(b"\x00\x01"),
                "at": datetime(2026, 1, 2, tzinfo=UTC),
                "ref": ObjectId("0123456789abcdef01234567"),
            }
        )
        yield db


def _client(db: AsyncDatabase[Any]) -> Any:
    toolbox = Toolbox(
        DataService(
            db, Policy(mode=Mode.READ_ONLY), models={"readings": Reading}
        )
    )
    return mcp.Client(
        server_module.build_server(toolbox, name="t", version="1")
    )


async def test_tool_text_is_strict_json_equal_to_the_structured_result(
    shop: AsyncDatabase[Any],
) -> None:
    async with _client(shop) as client:
        result = await client.call_tool(
            "query",
            {"collection": "readings", "pipeline": [{"$match": {}}]},
        )
    parsed = json.loads(result.content[0].text, parse_constant=_refuse)
    assert parsed == result.structured_content
    document = parsed["documents"][0]
    assert document["nan"] == {"$numberDouble": "NaN"}
    assert document["inf"] == {"$numberDouble": "Infinity"}
    assert document["low"] == {"$numberDouble": "-Infinity"}


async def test_resource_text_is_strict_json(shop: AsyncDatabase[Any]) -> None:
    async with _client(shop) as client:
        result = await client.read_resource("beanie://collection/readings")
    parsed = json.loads(result.contents[0].text, parse_constant=_refuse)
    assert parsed["ok"] is True
