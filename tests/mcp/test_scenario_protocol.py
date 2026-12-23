"""Scenarios of the MCP protocol surface: resources and prompts next to the tools."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from beanie import Document
from beanie.platform.mcp._server import build_server
from tests.support.database import init_on, scratch_database, server_dsn
from tests.support.mcp import LocalAssistant

pytestmark = pytest.mark.scenario

mcp = pytest.importorskip("mcp")
stdio = pytest.importorskip("mcp.client.stdio")

BIG = {
    "collection": "orders",
    "pipeline": [{"$match": {"amount": {"$gt": 20}}}],
}


class Order(Document):
    status: str = ""
    amount: int = 0

    class Settings:
        name = "orders"


async def _read(client: Any, uri: str) -> tuple[str, Any]:
    result = await client.read_resource(uri)
    assert len(result.contents) == 1
    content = result.contents[0]
    return content.mime_type, json.loads(content.text)


async def test_mcp_11_every_resource_equals_its_tool_and_prompts_name_their_arguments() -> (
    None
):
    async with scratch_database("mcp_resources") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_many(
            [{"status": "paid", "amount": 10 * i} for i in range(4)]
        )
        box = LocalAssistant(db, "orders:view,query", models=[Order])
        saved = await box.call(
            "saved", {"action": "save", "name": "big", **BIG}
        )
        assert saved["ok"] is True, saved
        server = build_server(box.box, name="t", version="1")
        tool_for = {
            "beanie://query": ("describe", {"topic": "query"}),
            "beanie://policy": ("describe", {"topic": "policy"}),
            "beanie://collections": ("describe", {"topic": "database"}),
            "beanie://collection/orders": (
                "describe",
                {"topic": "collection", "collection": "orders"},
            ),
            "beanie://saved/big": ("saved", {"action": "show", "name": "big"}),
            "beanie://recipe/top_values": (
                "describe",
                {"topic": "recipes", "recipe": "top_values"},
            ),
        }
        async with mcp.Client(server) as client:
            for uri, (tool, arguments) in tool_for.items():
                mime, body = await _read(client, uri)
                assert mime == "application/json", uri
                assert body == await box.call(tool, arguments), uri
            explore = await client.get_prompt(
                "explore", {"collection": "orders"}
            )
            top = await client.get_prompt(
                "top_values",
                {"collection": "orders", "field": "amount", "n": "3"},
            )
        text = explore.messages[0].content.text
        assert "orders" in text
        assert "describe" in text
        asked = top.messages[0].content.text
        assert '"n": 3' in asked
        assert '"n": "3"' not in asked


STDIO_MODELS = (
    "from beanie import Document\n\n\n"
    "class Order(Document):\n"
    "    n: int = 0\n\n"
    "    class Settings:\n"
    '        name = "orders"\n'
)


def _server_command(root: Path, database: str) -> list[str]:
    return [
        sys.executable,
        "-c",
        "from beanie.executors.cli import cli; cli()",
        "--root",
        str(root),
        "mcp",
        "--models",
        "stdio_models",
        "--database",
        database,
    ]


async def test_mcp_09_a_stdio_server_keeps_stdout_for_the_protocol_and_exits_on_eof(
    tmp_path: Path,
) -> None:
    (tmp_path / "stdio_models.py").write_text(STDIO_MODELS, encoding="utf-8")
    async with scratch_database("mcp_stdio_e2e") as db:
        await db["orders"].insert_many([{"n": 1}, {"n": 2}])
        command = _server_command(tmp_path, db.name)
        environment = {"BEANIE_URI": server_dsn()}
        log = tmp_path / "server.stderr"
        with log.open("w", encoding="utf-8") as errlog:
            parameters = mcp.StdioServerParameters(
                command=command[0], args=command[1:], env=environment
            )
            async with (
                stdio.stdio_client(parameters, errlog=errlog) as (read, write),
                mcp.ClientSession(read, write) as session,
            ):
                await session.initialize()
                described = await session.call_tool("describe", {})
                assert described.is_error is False
                assert described.structured_content["ok"] is True
                assert [
                    c["name"]
                    for c in described.structured_content["collections"]
                ] == ["orders"]
                queried = await session.call_tool(
                    "query", {"collection": "orders", "pipeline": []}
                )
                assert queried.is_error is False
                assert queried.structured_content["count"] == 2
        audit = [
            json.loads(line)
            for line in log.read_text(encoding="utf-8").splitlines()
            if line.startswith("{")
        ]
        assert "aggregate" in {record["operation"] for record in audit}
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, **environment},
        )
        try:
            assert process.stdin is not None
            messages = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "scenario", "version": "1"},
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "query",
                        "arguments": {"collection": "orders", "pipeline": []},
                    },
                },
            ]
            assert process.stdout is not None
            first = messages[0]
            process.stdin.write(json.dumps(first).encode() + b"\n")
            await process.stdin.drain()
            opened = json.loads(
                await asyncio.wait_for(process.stdout.readline(), timeout=60)
            )
            assert opened["id"] == 1
            for message in messages[1:]:
                process.stdin.write(json.dumps(message).encode() + b"\n")
            await process.stdin.drain()
            answered = json.loads(
                await asyncio.wait_for(process.stdout.readline(), timeout=60)
            )
            process.stdin.close()
            out, err = await asyncio.wait_for(
                process.communicate(), timeout=60
            )
            assert process.returncode == 0
            assert out == b""
            assert answered["id"] == 2
            assert answered["jsonrpc"] == "2.0"
            assert answered["result"]["isError"] is False
        finally:
            if process.returncode is None:
                process.kill()
            await process.wait()
        records = [json.loads(line) for line in err.decode().splitlines()]
        assert "aggregate" in {record["operation"] for record in records}
