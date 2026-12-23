"""Feature test (SEC-AUDIT S3-013): a number that JSON cannot carry (1e999, the
literal Infinity) in a query gives an ordinary tool answer over the real
transport, not a protocol error after the query ran, and the audit agrees with
the answer."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access import RunMode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.mcp import McpConfig
from tests.support.database import init_on, scratch_database
from tests.support.mcp import serving_local

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("uvicorn")

HEADERS = {
    "content-type": "application/json",
    "accept": "application/json, text/event-stream",
}

PIPELINE = (
    '{"collection": "s3_parcels", '
    '"pipeline": [{"$match": {"weight": {"$lt": %s}}}]}'
)
CODE = '{"code": "frame(\\"s3_parcels\\").filter(col(\\"weight\\") < 1e999)"}'

BODIES = {
    "Infinity literal in a pipeline": PIPELINE % "Infinity",
    "1e999 in a pipeline": PIPELINE % "1e999",
    "1e999 in code": CODE,
}


class Parcel(Document):
    weight: float = 0.0

    class Settings:
        name = "s3_parcels"


@pytest.fixture
async def database() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("s3_non_finite") as db:
        await init_on(db, Parcel, skip_indexes=True)
        await db["s3_parcels"].insert_one({"weight": 1.5})
        yield db


def _payload(text: str) -> dict[str, Any]:
    for line in text.splitlines():
        if line.startswith("data: "):
            return json.loads(line.removeprefix("data: "))
    return json.loads(text)


@pytest.mark.parametrize("name", list(BODIES))
async def test_a_non_finite_number_is_answered_as_a_tool_answer(
    database: AsyncDatabase[Any], name: str
) -> None:
    audit = MemoryAudit()
    config = McpConfig(run=RunMode.LOCAL, mode=Mode.READ_ONLY)
    request = (
        '{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": '
        '{"name": "query", "arguments": ' + BODIES[name] + "}}"
    )
    async with (
        serving_local(database, config, audit, models=[Parcel]) as url,
        httpx2.AsyncClient(timeout=30) as client,
    ):
        response = await client.post(
            url, content=request.encode(), headers=HEADERS
        )
    payload = _payload(response.text)
    assert "error" not in payload, payload  # not a protocol error
    answer = json.loads(payload["result"]["content"][0]["text"])
    assert isinstance(answer["ok"], bool)
    # a request refused before it ran has no event; an event that exists
    # never says ok for an answer that is a refusal
    for event in audit.events:
        assert event.ok is answer["ok"]
        assert bool(event.error) is (not answer["ok"])
