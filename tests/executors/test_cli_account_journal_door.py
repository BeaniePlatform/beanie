"""Feature tests: CLI account mutations record via='cli' and token=None in the edit log."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._journal import journal_collection
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_cli_account_mutations_log_via_cli_without_token(
    sync_database: Database[Any],
    product: str,
) -> None:
    runner = CliRunner()
    base = [
        product,
        "--connection-string",
        _server_base_uri(),
        "--database",
        sync_database.name,
    ]

    steps = [
        [
            *base,
            "role",
            "create",
            "support",
            "--mode",
            "read-only",
            "--collections",
            "selected",
            "--select-name",
            "orders",
        ],
        [*base, "user", "create", "ann", "--role", "support"],
        [*base, "token", "create", "ann", "--name", "laptop"],
        [*base, "token", "revoke", "ann", "laptop"],
        [*base, "user", "delete", "ann"],
        [*base, "role", "delete", "support"],
    ]

    for args in steps:
        result = runner.invoke(cli, args)
        assert result.exit_code == 0, f"{args!r} failed: {result.output}"

    rows = list(
        sync_database[journal_collection(SERVICE_COLLECTION)]
        .find({"security": True})
        .sort("_id", 1)
    )
    actions = [row["action"] for row in rows]
    for expected in (
        "role_rights",
        "user_add",
        "token_create",
        "token_revoke",
        "user_delete",
        "role_delete",
    ):
        assert expected in actions, f"missing {expected!r} in {actions!r}"

    for row in rows:
        assert (row["user"], row["via"], row["token"]) == (None, "cli", None)
        assert row["security"] is True
        assert row["status"] == "done"
        assert row["detail"]["by"] == "command line"
