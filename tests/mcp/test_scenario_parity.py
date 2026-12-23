"""Scenarios where two ways of doing one thing must give one result: the command line and Python, local and server."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx2
import pytest
from click.testing import CliRunner
from pymongo import AsyncMongoClient, MongoClient

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.executors.cli import cli
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._presets import preset
from beanie.platform.mcp import McpConfig
from tests.support.database import (
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.mcp import connected, serving, serving_local

pytestmark = pytest.mark.scenario

CONFIG = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)


class Order(Document):
    total: int = 0
    status: str = ""

    class Settings:
        name = "orders"


def _cli(database: str, *args: str) -> str:
    result = CliRunner().invoke(
        cli,
        [
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            database,
            *args,
        ],
    )
    assert result.exit_code == 0, result.output
    return result.output


def _stored(database: str) -> dict[str, list[dict[str, Any]]]:
    """Every row of the account collections, without what differs by nature
    (ids, times, the hash and the hint of a secret)."""
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        rows: dict[str, list[dict[str, Any]]] = {}
        for name in sorted(client[database].list_collection_names()):
            if name.endswith(("_roles", "_users", "_tokens", "_identifiers")):
                rows[name.removeprefix("_beanie_admin")] = [
                    {
                        key: value
                        for key, value in row.items()
                        if key
                        not in {
                            "_id",
                            "user_id",
                            "created_at",
                            "last_login",
                            "last_used",
                            "used_at",
                            "updated_at",
                            "secret_hash",
                            "hint",
                        }
                    }
                    for row in client[database][name].find({})
                ]
        return rows
    finally:
        client.close()


async def _answers(
    database: str, secret: str
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """`describe` as the token sees it: the database, the policy, one collection."""
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    try:
        db = mongo[database]
        await init_on(db, Order, skip_indexes=True)
        found = []
        async with (
            serving(db, CONFIG, MemoryAudit(), models=[Order]) as (url, _),
            connected(url, secret) as session,
        ):
            for arguments in (
                {},
                {"topic": "policy"},
                {"topic": "collection", "collection": "orders"},
            ):
                result = await session.call_tool("describe", arguments)
                found.append(json.loads(result.content[0].text))
        first, second, third = found
        return first, second, third
    finally:
        await mongo.close()


async def test_mcp_69_the_command_line_and_python_make_the_same_accounts() -> (
    None
):
    by_command = unique_database_name("mcp_parity_cli")
    by_python = unique_database_name("mcp_parity_py")
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        # the command line
        await asyncio.to_thread(
            _cli, by_command, "role", "create", "analyst", "--preset", "viewer"
        )
        await asyncio.to_thread(
            _cli, by_command, "user", "create", "ann", "--role", "analyst"
        )
        output = await asyncio.to_thread(
            _cli,
            by_command,
            "token",
            "create",
            "ann",
            "--name",
            "laptop",
            "--scope",
            "read",
            "--scope",
            "aggregate",
        )
        [cli_secret] = re.findall(r"\bbmcp_[A-Za-z0-9_\-]+", output)

        # Python
        mongo: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
        try:
            accounts = Accounts(mongo[by_python])
            await accounts._start(indexes=True)
            analyst = preset("viewer").role("analyst")
            await accounts.create_role(analyst)
            await accounts.create_user("ann", [analyst.name])
            py_secret, _ = await accounts.create_token(
                "ann",
                "laptop",
                rights={Right.READ, Right.QUERY},
            )
        finally:
            await mongo.close()

        stored_by_command = _stored(by_command)
        stored_by_python = _stored(by_python)
        assert stored_by_command.keys() == stored_by_python.keys()
        assert stored_by_command["_tokens"] == stored_by_python["_tokens"]
        assert stored_by_command["_users"] == stored_by_python["_users"]
        assert stored_by_command["_roles"] == stored_by_python["_roles"]
        assert stored_by_command["_roles"][0]["name"] == "analyst"
        assert stored_by_command["_tokens"][0]["limit"] == {
            "scope": "read-only aggregate read"
        }

        # the same token answers the same
        cli_answers = await _answers(by_command, cli_secret)
        python_answers = await _answers(by_python, py_secret)

        def same_database(value: Any, name: str) -> Any:
            return json.loads(json.dumps(value).replace(name, "<db>"))

        for one, other in zip(cli_answers, python_answers, strict=True):
            assert same_database(one, by_command) == same_database(
                other, by_python
            )
        assert cli_answers[0]["ok"] is True
        assert [c["name"] for c in cli_answers[0]["collections"]] == ["orders"]
    finally:
        client.drop_database(by_command)
        client.drop_database(by_python)
        client.close()


class Shop(Document):
    status: str = ""
    total: int = 0

    class Settings:
        name = "shop_orders"


REQUESTS: list[tuple[str, dict[str, Any]]] = [
    ("describe", {}),
    (
        "query",
        {
            "collection": "shop_orders",
            "pipeline": [
                {"$match": {"status": "paid"}},
                {"$sort": {"total": 1}},
            ],
        },
    ),
    ("query", {"code": 'Shop.find(Shop.status == "paid")'}),
    (
        "query",
        {
            "recipe": "top_values",
            "args": {"collection": "shop_orders", "field": "status"},
        },
    ),
    (
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "shop_orders",
            "documents": [{"status": "new", "total": 5}],
            "dry_run": True,
        },
    ),
    (
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "shop_orders",
            "documents": [{"status": "new", "total": 5}],
        },
    ),
    (
        "query",
        {
            "collection": "shop_orders",
            "pipeline": [{"$match": {"$where": "this.total > 1"}}],
        },
    ),
]


def _without_ids(value: Any) -> Any:
    """The answer without the ids the database made."""
    if isinstance(value, dict):
        return {
            key: _without_ids(item)
            for key, item in value.items()
            if key not in {"_id", "ids"}
        }
    if isinstance(value, list):
        return [_without_ids(item) for item in value]
    return value


async def test_mcp_70_local_and_server_mode_answer_the_same_except_where_documented() -> (
    None
):
    editor = preset("editor").role("editor")
    local_config = McpConfig(run=RunMode.LOCAL, local_role=editor)
    async with scratch_database("mcp_parity_modes") as db:
        await init_on(db, Shop, skip_indexes=True)
        await db["shop_orders"].insert_many(
            [
                {"status": "paid", "total": 30},
                {"status": "paid", "total": 10},
                {"status": "new", "total": 20},
                {"status": "paid", "total": 20},
            ]
        )
        async with (
            serving_local(db, local_config, MemoryAudit(), models=[Shop]) as (
                local_url
            ),
            serving(db, CONFIG, MemoryAudit(), models=[Shop]) as (
                server_url,
                accounts,
            ),
        ):
            await accounts.create_role(editor)
            await accounts.create_user("ann", [editor.name])
            secret, _ = await accounts.create_token(
                "ann", "laptop", mode=Mode.NO_DELETE
            )
            local_answers: list[dict[str, Any]] = []
            server_answers: list[dict[str, Any]] = []
            async with (
                httpx2.AsyncClient(timeout=30) as plain,
                connected(local_url, None) as local,
                connected(server_url, secret) as server,
            ):
                for tool, arguments in REQUESTS:
                    for session, into in (
                        (local, local_answers),
                        (server, server_answers),
                    ):
                        result = await session.call_tool(tool, arguments)
                        into.append(json.loads(result.content[0].text))
                for session, into in (
                    (local, local_answers),
                    (server, server_answers),
                ):
                    result = await session.call_tool(
                        "describe", {"topic": "policy"}
                    )
                    into.append(json.loads(result.content[0].text))
                # the server wants a token, the local run wants none
                no_token = await plain.post(server_url, json={})
                assert no_token.status_code == 401

        assert len(local_answers) == len(server_answers) == len(REQUESTS) + 1
        local_policy, server_policy = local_answers[-1], server_answers[-1]
        for number, (one, other) in enumerate(
            zip(local_answers[:-1], server_answers[:-1], strict=True)
        ):
            assert _without_ids(one) == _without_ids(other), REQUESTS[number]
        # what the answers carry
        assert [c["name"] for c in local_answers[0]["collections"]] == [
            "shop_orders"
        ]
        assert [d["total"] for d in local_answers[1]["documents"]] == [
            10,
            20,
            30,
        ]
        assert local_answers[1]["cost"] == server_answers[1]["cost"]
        assert local_answers[2]["python"] == server_answers[2]["python"]
        assert local_answers[4]["dry_run"] is True
        assert (local_answers[5]["matched"], local_answers[5]["affected"]) == (
            1,
            1,
        )
        assert local_answers[6]["ok"] is False
        assert "$where" in local_answers[6]["error"]
        assert local_answers[6]["hint"]
        # the documented differences: how a client logs in
        assert local_policy["auth"].startswith("none (local mode)")
        assert server_policy["auth"].startswith("a token for every client")
        assert local_policy.keys() == server_policy.keys()
        for key in local_policy.keys() - {"auth"}:
            assert local_policy[key] == server_policy[key], key
