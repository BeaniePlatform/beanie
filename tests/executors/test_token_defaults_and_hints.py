"""CLI token defaults (90d, 1y, never), token_create security log, and least-privilege hints."""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Iterator
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo import AsyncMongoClient, MongoClient

from beanie import Document
from beanie.executors._accounts import (
    role_group,
    token_group,
    user_group,
)
from beanie.executors._common import Connection
from beanie.executors.cli import cli
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._journal import Journal
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.feature


class CatalogItem(Document):
    title: str


@pytest.fixture
def conn() -> Iterator[Connection]:
    name = unique_database_name("cli_tok_defaults")
    dsn = server_dsn()
    client: MongoClient[Any] = MongoClient(dsn)
    try:
        yield Connection(dsn, None, None, name, 5000, "_beanie_admin")
    finally:
        client.drop_database(name)
        client.close()


def _run(group: Any, conn: Connection, *args: str) -> Any:
    return CliRunner().invoke(group, list(args), obj=conn)


def _tokens_of(conn: Connection, user: str) -> list[Any]:
    async def fetch() -> list[Any]:
        client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
        try:
            assert conn.database is not None
            accounts = Accounts(client[conn.database], conn.collection)
            await accounts._start()
            return await accounts.tokens(user)
        finally:
            await client.close()

    return asyncio.run(fetch())


def _security_entries(conn: Connection) -> list[Any]:
    async def fetch() -> list[Any]:
        client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
        try:
            assert conn.database is not None
            journal = Journal(client[conn.database], conn.collection)
            return await journal.security_entries()
        finally:
            await client.close()

    return asyncio.run(fetch())


def test_cli_token_create_defaults_to_90_days_and_supports_1y_and_never(
    conn: Connection,
) -> None:
    assert (
        _run(
            role_group, conn, "create", "viewer", "--preset", "viewer"
        ).exit_code
        == 0
    )
    assert (
        _run(user_group, conn, "create", "ann", "--role", "viewer").exit_code
        == 0
    )

    today = dt.datetime.now(dt.UTC).date()

    default_res = _run(token_group, conn, "create", "ann", "--name", "laptop")
    assert default_res.exit_code == 0, default_res.output
    expected_90d = today + dt.timedelta(days=90)
    assert expected_90d.isoformat() in default_res.output

    year_res = _run(
        token_group,
        conn,
        "create",
        "ann",
        "--name",
        "yearly",
        "--expires",
        "1y",
    )
    assert year_res.exit_code == 0, year_res.output

    never_res = _run(
        token_group,
        conn,
        "create",
        "ann",
        "--name",
        "endless",
        "--expires",
        "never",
    )
    assert never_res.exit_code == 0, never_res.output

    by_name = {tok.name: tok for tok in _tokens_of(conn, "ann")}
    assert by_name["laptop"].expires == expected_90d
    assert by_name["yearly"].expires == today + dt.timedelta(days=365)
    assert by_name["endless"].expires is None


def test_cli_token_create_writes_token_create_security_log_entry(
    conn: Connection,
) -> None:
    assert (
        _run(
            role_group, conn, "create", "viewer", "--preset", "viewer"
        ).exit_code
        == 0
    )
    assert (
        _run(user_group, conn, "create", "ann", "--role", "viewer").exit_code
        == 0
    )

    created = _run(token_group, conn, "create", "ann", "--name", "laptop")
    assert created.exit_code == 0, created.output

    entries = [
        entry
        for entry in _security_entries(conn)
        if entry.action == "token_create"
    ]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.status == "done"
    assert entry.detail["target"] == "ann"
    assert entry.detail["before"] is None
    assert entry.detail["after"] == "laptop"
    assert entry.detail["by"] == "command line"
    assert "bmcp_" not in str(entry.detail)


def test_cli_hints_guide_least_privilege_and_runnable_commands(
    conn: Connection,
) -> None:
    empty_list = CliRunner().invoke(
        cli,
        [
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            conn.database or "",
            "user",
            "list",
        ],
    )
    assert empty_list.exit_code == 0, empty_list.output
    assert "--role" in empty_list.output

    missing_role = CliRunner().invoke(
        cli,
        [
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            conn.database or "",
            "user",
            "create",
            "ann",
            "--role",
            "viewer",
        ],
    )
    assert missing_role.exit_code != 0
    assert "role create" in missing_role.output
    assert "--preset" in missing_role.output

    help_out = CliRunner().invoke(cli, ["mcp", "token", "create", "--help"])
    assert help_out.exit_code == 0
    assert "90d" in help_out.output
    assert "never" in help_out.output
    assert "does not expire" not in help_out.output.lower()
    assert "same as its user" not in help_out.output.lower()
    assert "never an administrator" in help_out.output.lower() or (
        "data rights only" in help_out.output.lower()
    )

    server_empty = CliRunner().invoke(
        cli,
        [
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            conn.database or "",
            "--models",
            "tests.executors.test_token_defaults_and_hints",
            "--run",
            "server",
            "--transport",
            "http",
        ],
    )
    assert server_empty.exit_code != 0
    assert "role create" in server_empty.output
    assert "--role" in server_empty.output
