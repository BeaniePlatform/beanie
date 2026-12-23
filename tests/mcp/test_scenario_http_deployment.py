"""Scenarios of the MCP HTTP server in a deployment: several pods and a reverse proxy."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx2
import pytest

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import (
    SERVICE_COLLECTION,
    Accounts,
)
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._journal import journal_collection
from beanie.platform.access._presets import preset
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from tests.support.database import init_on, scratch_database
from tests.support.mcp import serving

pytestmark = pytest.mark.scenario

pytest.importorskip("mcp")
pytest.importorskip("uvicorn")

CONFIG = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)


class Order(Document):
    n: int = 0
    status: str = ""

    class Settings:
        name = "orders"


HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def _rpc(
    method: str, params: dict[str, Any], number: int = 1
) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": number, "method": method, "params": params}


def _body(response: httpx2.Response) -> dict[str, Any]:
    """The JSON-RPC message of an answer (a server-sent event or plain JSON)."""
    for line in response.text.splitlines():
        if line.startswith("data:"):
            message: dict[str, Any] = json.loads(line.removeprefix("data:"))
            return message
    plain: dict[str, Any] = response.json()
    return plain


async def _tool(
    client: httpx2.AsyncClient,
    url: str,
    secret: str,
    tool: str,
    arguments: dict[str, Any],
    **headers: str,
) -> tuple[httpx2.Response, dict[str, Any]]:
    response = await client.post(
        url,
        headers={**HEADERS, "Authorization": f"Bearer {secret}", **headers},
        json=_rpc("tools/call", {"name": tool, "arguments": arguments}),
    )
    assert response.status_code == 200, response.text
    result = _body(response)["result"]
    answer: dict[str, Any] = json.loads(result["content"][0]["text"])
    return response, answer


async def _secret(accounts: Accounts, user: str, label: str) -> str:
    secret, _ = await accounts.create_token(user, label, mode=Mode.NO_DELETE)
    return secret


async def test_mcp_37_two_pods_serve_one_database_without_sticky_sessions() -> (
    None
):
    async with scratch_database("mcp_pods") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_many([{"n": 1}, {"n": 2}, {"n": 3}])
        async with (
            serving(
                db,
                CONFIG,
                MemoryAudit(),
                models=[Order],
                store=QueryStore(
                    backing=ServiceBacking(db, CONFIG.service_collection)
                ),
            ) as (pod_a, accounts),
            serving(
                db,
                CONFIG,
                MemoryAudit(),
                models=[Order],
                store=QueryStore(
                    backing=ServiceBacking(db, CONFIG.service_collection)
                ),
            ) as (pod_b, _),
            httpx2.AsyncClient(timeout=30) as client,
        ):
            editor = preset("editor").role("editor")
            await accounts.create_role(editor)
            await accounts.create_user("ann", [editor.name])
            secret = await _secret(accounts, "ann", "laptop")
            opened = await client.post(
                pod_a,
                headers={**HEADERS, "Authorization": f"Bearer {secret}"},
                json=_rpc(
                    "initialize",
                    {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "scenario", "version": "1"},
                    },
                ),
            )
            assert opened.status_code == 200
            assert "mcp-session-id" not in opened.headers
            saved_response, saved = await _tool(
                client,
                pod_a,
                secret,
                "saved",
                {
                    "action": "save",
                    "name": "shared_q",
                    "collection": "orders",
                    "pipeline": [{"$match": {"n": {"$gt": 1}}}],
                },
            )
            assert saved["ok"] is True, saved
            assert "mcp-session-id" not in saved_response.headers
            other_response, read = await _tool(
                client,
                pod_b,
                secret,
                "query",
                {"saved": "shared_q"},
                **{"Mcp-Session-Id": "made-up-on-another-pod"},
            )
            assert read["ok"] is True, read
            assert sorted(d["n"] for d in read["documents"]) == [2, 3]
            assert "mcp-session-id" not in other_response.headers
            _, written = await _tool(
                client,
                pod_b,
                secret,
                "change",
                {
                    "way": "object",
                    "step": "insert",
                    "collection": "orders",
                    "documents": [{"n": 4}],
                },
            )
            assert written["ok"] is True, written
            _, seen = await _tool(
                client,
                pod_a,
                secret,
                "query",
                {"collection": "orders", "pipeline": [{"$match": {"n": 4}}]},
            )
            assert [d["n"] for d in seen["documents"]] == [4]
        journal = [
            row
            async for row in db[journal_collection(SERVICE_COLLECTION)].find(
                {"security": False}
            )
        ]
        assert [row["action"] for row in journal] == ["saved_save", "insert"]


async def _new_token_status(
    client: httpx2.AsyncClient, url: str, secret: str, forwarded: str
) -> int:
    response = await client.post(
        url,
        headers={
            **HEADERS,
            "Authorization": f"Bearer {secret}",
            "X-Forwarded-For": forwarded,
        },
        json=_rpc("tools/call", {"name": "describe", "arguments": {}}),
    )
    return response.status_code


async def _flood(
    client: httpx2.AsyncClient, url: str, forwarded: str
) -> set[int]:
    statuses: set[int] = set()
    for number in range(310):
        response = await client.post(
            url,
            headers={
                **HEADERS,
                "Authorization": f"Bearer bmcp_{number:08d}-{forwarded}",
                "X-Forwarded-For": forwarded,
            },
            json=_rpc("tools/list", {}),
        )
        statuses.add(response.status_code)
    return statuses


async def test_mcp_44_a_trusted_proxy_separates_clients_and_an_untrusted_peer_cannot_spoof() -> (
    None
):
    async with scratch_database("mcp_proxy") as db:
        await init_on(db, Order, skip_indexes=True)
        async with httpx2.AsyncClient(timeout=30) as client:
            async with serving(
                db,
                CONFIG,
                MemoryAudit(),
                models=[Order],
                proxy_headers=True,
                forwarded_allow_ips="127.0.0.1",
            ) as (url, accounts):
                editor = preset("editor").role("editor")
                await accounts.create_role(editor)
                await accounts.create_user("ann", [editor.name])
                first = await _secret(accounts, "ann", "one")
                second = await _secret(accounts, "ann", "two")
                assert await _flood(client, url, "203.0.113.10") == {401, 429}
                assert (
                    await _new_token_status(client, url, first, "203.0.113.10")
                    == 429
                )
                assert (
                    await _new_token_status(
                        client, url, second, "203.0.113.20"
                    )
                    == 200
                )
            async with serving(
                db,
                CONFIG,
                MemoryAudit(),
                models=[Order],
                proxy_headers=True,
                forwarded_allow_ips="203.0.113.250",
            ) as (url, accounts):
                third = await _secret(accounts, "ann", "three")
                assert await _flood(client, url, "203.0.113.10") == {401, 429}
                assert (
                    await _new_token_status(client, url, third, "203.0.113.20")
                    == 429
                )


async def test_mcp_44_five_tokens_from_one_address_log_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with scratch_database("mcp_proxy_warn") as db:
        await init_on(db, Order, skip_indexes=True)
        async with (
            serving(db, CONFIG, MemoryAudit(), models=[Order]) as (
                url,
                accounts,
            ),
            httpx2.AsyncClient(timeout=30) as client,
        ):
            editor = preset("editor").role("editor")
            await accounts.create_role(editor)
            await accounts.create_user("ann", [editor.name])
            with caplog.at_level(
                logging.WARNING, logger="beanie.platform.mcp"
            ):
                for number in range(5):
                    secret = await _secret(accounts, "ann", f"t{number}")
                    response = await client.post(
                        url,
                        headers={
                            **HEADERS,
                            "Authorization": f"Bearer {secret}",
                        },
                        json=_rpc("tools/list", {}),
                    )
                    assert response.status_code == 200
        warned = [
            r.getMessage()
            for r in caplog.records
            if "same address" in r.getMessage()
        ]
        assert len(warned) == 1
        assert "--proxy-headers" in warned[0]
        assert "--forwarded-allow-ips" in warned[0]
