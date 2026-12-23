"""An unscoped MCP token of an administrator never acts as administrator."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.mcp import McpConfig
from tests.support.database import init
from tests.support.mcp import connected, serving

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("uvicorn")
pytest.importorskip("mcp.client.streamable_http")


class Shipment(Document):
    code: str


class Payroll(Document):
    worker: str


READER = AccessRole(
    name="reader",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights=frozenset({Right.READ, Right.QUERY}),
)


@pytest.fixture
async def warehouse() -> AsyncIterator[AsyncDatabase[Any]]:
    async with init(
        Shipment, Payroll, skip_indexes=True, skip_search_indexes=True
    ) as handle:
        await Shipment(code="SHP-1").insert()
        await Payroll(worker="ann").insert()
        yield handle.database


async def _call(
    client: Any, tool: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    answer = json.loads(result.content[0].text)
    assert isinstance(answer, dict)
    return answer


async def test_unscoped_admin_token_sees_no_denied_names_and_no_other_saved_queries(
    warehouse: AsyncDatabase[Any],
) -> None:
    config = McpConfig(
        run=RunMode.SERVER,
        mode=Mode.FULL,
        exclude_names=("secretpay",),
    )
    async with serving(
        warehouse,
        config,
        MemoryAudit(),
        models=[Shipment, Payroll],
    ) as (url, accounts):
        await accounts.create_role(READER)
        await accounts.create_user("root", [ADMINISTRATOR.name])
        await accounts.create_user("ann", [READER.name])

        ann_secret, _ = await accounts.create_token("ann", "ann-client")
        async with connected(url, ann_secret) as ann_client:
            saved_resp = await _call(
                ann_client,
                "saved",
                {
                    "action": "save",
                    "name": "ann_shipments",
                    "description": "Ann's saved query",
                    "code": "Shipment.find()",
                },
            )
            assert saved_resp["ok"] is True

        root_secret, root_token = await accounts.create_token("root", "laptop")
        assert root_token.expires is not None

        async with connected(url, root_secret) as root_client:
            policy_resp = await _call(
                root_client, "describe", {"topic": "policy"}
            )
            saved_list = await _call(root_client, "saved", {"action": "list"})
            describe_resp = await _call(root_client, "describe", {})

    assert policy_resp["ok"] is True
    assert "denied_collections" not in policy_resp
    assert "secretpay" not in json.dumps(policy_resp)
    assert saved_list["ok"] is True
    assert all(row["name"] != "ann_shipments" for row in saved_list["queries"])
    assert describe_resp["ok"] is True
    assert any(
        col["name"] == Shipment.beanie_model.collection_name
        for col in describe_resp["collections"]
    )
