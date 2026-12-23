"""Product scenarios for MCP local mode, server mode, journaling, and user/role/token CLI management."""

import asyncio
import datetime as dt
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import ConfigDict
from pymongo import MongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import ConnectionFailure

from beanie import Document
from beanie._modes import Mode
from beanie._probes import Probes
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION, Accounts
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._journal import journal_collection
from beanie.platform.access._presets import preset
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._router import PrincipalRouter
from tests.support.database import (
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.mcp import (
    LocalAssistant as _LocalAssistant,
)
from tests.support.mcp import (
    assert_refused,
    connected,
    invoke_mcp,
    serving,
    write_mcp_config,
)

pytestmark = pytest.mark.scenario

pytest.importorskip("mcp")
pytest.importorskip("uvicorn")
pytest.importorskip("mcp.client.streamable_http")


class Order(Document):
    status: str = ""
    total: int = 0
    note: str = ""

    class Settings:
        name = "orders"


class Customer(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


MODELS: tuple[type[Document], ...] = (Order, Customer)


class LocalAssistant(_LocalAssistant):
    """The assistant of these tests: it serves the models above unless it is
    given others."""

    def __init__(
        self,
        db: AsyncDatabase[Any],
        *grant: Any,
        models: Sequence[type[Document]] = MODELS,
        **options: Any,
    ) -> None:
        super().__init__(db, *grant, models=models, **options)


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_scenario_local_server") as db:
        await init_on(db, *MODELS, skip_indexes=True)
        await db["orders"].insert_many(
            [
                {"status": "paid" if i % 2 else "new", "total": 10 * (i + 1)}
                for i in range(4)
            ]
        )
        await db["customers"].insert_many([{"name": "ann"}, {"name": "bob"}])
        yield db


# -- local mode rights and config ---------------------------------------------


async def test_local_mode_grants_patterns_and_visibility(
    shop: AsyncDatabase[Any],
) -> None:
    default = LocalAssistant(shop)
    assert "change" not in default.tools
    read = await default.call("query", {"collection": "customers"})
    assert len(read["documents"]) == 2
    assert_refused(
        await default.call(
            "change",
            {
                "way": "object",
                "step": "insert",
                "collection": "customers",
                "documents": [{"name": "eve"}],
            },
        )
    )

    writer = LocalAssistant(shop, "orders:view,query,change", models=[Order])
    assert "change" in writer.tools
    updated = await writer.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"total": 10},
            "update": {"$set": {"status": "paid"}},
            "expected_count": 1,
        },
    )
    assert updated["affected"] == 1
    assert_refused(
        await writer.call(
            "change",
            {
                "way": "query",
                "step": "update",
                "collection": "customers",
                "filter": {"name": "ann"},
                "update": {"$set": {"name": "updated"}},
                "expected_count": 1,
            },
        )
    )

    wildcard = LocalAssistant(shop, "*:view,query")
    assert (await wildcard.call("query", {"collection": "customers"}))[
        "ok"
    ] is True

    prefix = LocalAssistant(shop, "ord*:view,query")
    listed = await prefix.call("describe", {})
    assert [c["name"] for c in listed["collections"]] == ["orders"]

    only_orders = LocalAssistant(shop, "orders:view,query")
    assert_refused(
        await only_orders.call("query", {"collection": "customers"})
    )


def test_local_config_refuses_bad_starts(
    tmp_path: Path,
) -> None:
    cases: list[tuple[str, list[str]]] = [
        ('[mcp.local]\ngrant = ["orders:view"]\n', []),
        ("mode = 'full'\n", []),
    ]
    for text, extra in cases:
        cfg_path = write_mcp_config(tmp_path, text)
        result = invoke_mcp(
            "--connection-string",
            server_dsn(),
            "--config",
            cfg_path,
            *extra,
        )
        assert result.exit_code != 0
        assert result.output.strip()

    for args in [
        ("--mode", "full"),
        ("--transport", "http", "--host", "0.0.0.0"),
        ("--run", "server", "--transport", "stdio"),
        ("--run", "cloud"),
    ]:
        result = invoke_mcp("--connection-string", server_dsn(), *args)
        assert result.exit_code != 0
        assert result.output.strip()


# -- server mode router, cache, startup, and probes ---------------------------


def _echo_app(name: str) -> Any:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        await asyncio.sleep(0)
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": name.encode()})

    return app


async def _post_mcp(router: PrincipalRouter, token: str) -> httpx2.Response:
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=router, client=("127.0.0.1", 1)),
        base_url="http://test",
    ) as client:
        return await client.post("/mcp", headers=headers)


async def test_server_router_token_revocation_and_cache_window() -> None:
    async with scratch_database("mcp_scenario_router") as db:
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        editor = preset("editor").role("editor")
        await accounts.create_role(editor)
        await accounts.create_user("ann", [editor.name])
        secret_now, _ = await accounts.create_token("ann", "laptop")

        uncached = PrincipalRouter(
            accounts,
            lambda principal: _echo_app(principal.name),
            cache_seconds=0,
        )
        ok = await _post_mcp(uncached, secret_now)
        assert ok.status_code == 200
        assert ok.text == "ann"

        await accounts.revoke_token("ann", "laptop")
        gone = await _post_mcp(uncached, secret_now)
        assert gone.status_code == 401
        assert "www-authenticate" in gone.headers

        secret_cached, _ = await accounts.create_token("ann", "desktop")
        cached = PrincipalRouter(
            accounts,
            lambda principal: _echo_app(principal.name),
            cache_seconds=60,
        )
        assert (await _post_mcp(cached, secret_cached)).status_code == 200
        await accounts.revoke_token("ann", "desktop")
        assert (await _post_mcp(cached, secret_cached)).status_code == 200


async def test_server_without_users_refuses_to_start() -> None:
    async with scratch_database("mcp_scenario_empty_server") as db:
        result = await asyncio.to_thread(
            invoke_mcp,
            "--connection-string",
            server_dsn(),
            "--database",
            db.name,
            "--run",
            "server",
            "--transport",
            "http",
        )
        assert result.exit_code != 0
        assert result.output.strip()


async def test_probes_ready_503_when_database_down_while_health_200() -> None:
    async def down() -> None:
        await asyncio.sleep(0)
        raise ConnectionFailure("no server")

    app = Probes(_echo_app("ok"), down)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        ready = await client.get("/ready")
        health = await client.get("/health")
    assert ready.status_code == 503
    assert health.status_code == 200


# -- journal over HTTP and history retain CLI ---------------------------------


async def test_http_session_journals_only_committed_changes_without_values(
    shop: AsyncDatabase[Any],
) -> None:
    config = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)
    async with serving(shop, config, MemoryAudit(), models=[Order]) as (
        url,
        accounts,
    ):
        editor = preset("editor").role("editor")
        await accounts.create_role(editor)
        await accounts.create_user("ann", [editor.name])
        secret, _ = await accounts.create_token(
            "ann", "laptop", mode=Mode.NO_DELETE
        )
        async with connected(url, secret) as client:
            await client.call_tool(
                "query", {"collection": "orders", "pipeline": []}
            )
            dry = await client.call_tool(
                "change",
                {
                    "way": "query",
                    "step": "update",
                    "collection": "orders",
                    "filter": {"total": 10},
                    "update": {"$set": {"status": "paid"}},
                    "dry_run": True,
                },
            )
            refused = await client.call_tool(
                "change",
                {
                    "way": "query",
                    "step": "update",
                    "collection": "orders",
                    "filter": {"total": 10},
                    "update": {"$where": "1"},
                },
            )
            update = await client.call_tool(
                "change",
                {
                    "way": "query",
                    "step": "update",
                    "collection": "orders",
                    "filter": {"total": 10},
                    "update": {"$set": {"status": "paid"}},
                    "expected_count": 1,
                },
            )
            insert = await client.call_tool(
                "change",
                {
                    "way": "object",
                    "step": "insert",
                    "collection": "orders",
                    "documents": [
                        {"total": 99, "status": "new", "note": "private"}
                    ],
                },
            )

    assert not dry.is_error
    assert refused.is_error
    assert not update.is_error
    assert not insert.is_error

    rows = [
        row
        async for row in shop[journal_collection(SERVICE_COLLECTION)]
        .find({"security": False})
        .sort("at", 1)
    ]
    assert [row["action"] for row in rows] == ["update", "insert"]
    assert "private" not in str(rows[1])
    everything = [
        str(row)
        for name in (
            SERVICE_COLLECTION,
            journal_collection(SERVICE_COLLECTION),
        )
        async for row in shop[name].find({})
    ]
    assert not any(secret in text for text in everything)


def test_history_retain_dry_run_counts_without_modifying() -> None:
    name = unique_database_name("mcp_hist_ret")
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        at = dt.datetime.now(dt.UTC) - dt.timedelta(days=3)
        client[name][journal_collection(SERVICE_COLLECTION)].insert_one(
            {"security": False, "action": "update", "at": at}
        )
        result = invoke_mcp(
            "--connection-string",
            server_dsn(),
            "--database",
            name,
            "history",
            "retain",
            "--ttl",
            "90d",
            "--dry-run",
        )
        assert result.exit_code == 0
        assert "would be stamped: 1" in result.output
    finally:
        client.drop_database(name)
        client.close()


# -- user, role, and token CLI lifecycle --------------------------------------


def _cli_on(db_name: str, *args: str) -> Any:
    return invoke_mcp(
        "--connection-string", server_dsn(), "--database", db_name, *args
    )


def test_cli_users_roles_tokens_and_refusals(tmp_path: Path) -> None:
    name = unique_database_name("mcp_cli_tok")
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        assert (
            _cli_on(
                name, "role", "create", "editor", "--preset", "editor"
            ).exit_code
            == 0
        )
        assert (
            _cli_on(
                name, "role", "create", "viewer", "--preset", "viewer"
            ).exit_code
            == 0
        )
        assert (
            _cli_on(
                name, "user", "create", "ann", "--role", "editor"
            ).exit_code
            == 0
        )
        assert "ann" in _cli_on(name, "user", "list").output

        assert (
            _cli_on(
                name,
                "role",
                "create",
                "support",
                "--preset",
                "viewer",
                "--collections",
                "non-sensitive",
            ).exit_code
            == 0
        )
        assert (
            _cli_on(
                name,
                "role",
                "create",
                "report",
                "--mode",
                "read-only",
                "--for-tokens",
            ).exit_code
            == 0
        )
        assert "report" in _cli_on(name, "role", "list").output

        by_right = _cli_on(
            name,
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
        assert by_right.exit_code == 0, by_right.output
        assert "aggregate" in by_right.output

        assert (
            _cli_on(
                name,
                "token",
                "create",
                "ann",
                "--name",
                "reader",
                "--scope",
                "read-only",
            ).exit_code
            == 0
        )
        assert (
            _cli_on(
                name,
                "token",
                "create",
                "ann",
                "--name",
                "temporary",
                "--scope",
                "read",
                "--scope",
                "aggregate",
                "--expires",
                "90d",
            ).exit_code
            == 0
        )
        assert (
            _cli_on(
                name, "token", "create", "ann", "--name", "same-as-ann"
            ).exit_code
            == 0
        )

        listed = _cli_on(name, "token", "list", "ann")
        assert listed.exit_code == 0
        assert "laptop" in listed.output
        assert "bmcp_" not in listed.output

        # Lowering the user role succeeds and token listing stays intact.
        assert _cli_on(name, "user", "role", "ann", "viewer").exit_code == 0
        assert "laptop" in _cli_on(name, "token", "list", "ann").output

        # Refusals
        refusal_commands: list[tuple[str, ...]] = [
            ("token", "create", "ann", "--name", "laptop", "--scope", "read"),
            ("token", "create", "zed", "--name", "x"),
            ("token", "create", "ann", "--name", "bad", "--scope", "fly"),
            ("token", "revoke", "ann", "nope"),
            ("user", "role", "zed", "viewer"),
            ("role", "delete", "administrator"),
            ("user", "create", "ann", "--role", "viewer"),
            (
                "role",
                "create",
                "bad_right",
                "--mode",
                "read-only",
                "--right",
                "fly",
            ),
            ("user", "create", "bob", "--role", "nope"),
        ]
        for args in refusal_commands:
            res = _cli_on(name, *args)
            assert res.exit_code != 0, args

        assert _cli_on(name, "token", "revoke", "ann", "laptop").exit_code == 0
    finally:
        client.drop_database(name)
        client.close()
