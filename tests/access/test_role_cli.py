"""Role CLI commands (`role create`, `role list`) and notebook login binding
on roles in `Accounts` and the CLI."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo import MongoClient

from beanie._modes import Mode
from beanie._rights import Right
from beanie.executors._accounts import role_group
from beanie.executors._common import Connection
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature


@pytest.fixture
def conn() -> Iterator[Connection]:
    name = unique_database_name("role_cli")
    dsn = server_dsn()
    client: MongoClient[Any] = MongoClient(dsn)
    try:
        yield Connection(dsn, None, None, name, 5000, "_beanie_admin")
    finally:
        client.drop_database(name)
        client.close()


def _run_role(conn: Connection, *args: str) -> Any:
    return CliRunner().invoke(role_group, list(args), obj=conn)


def _stored(conn: Connection, name: str) -> dict[str, Any]:
    assert conn.database is not None
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        doc = client[conn.database][f"{conn.collection}_roles"].find_one(
            {"name": name}
        )
    finally:
        client.close()
    assert doc is not None
    return doc


@pytest.mark.parametrize("spelling", ["non-sensitive", "non_sensitive"])
def test_role_create_with_mode_collections_and_rights(
    conn: Connection, spelling: str
) -> None:
    role_name = f"support-{spelling.replace('_', '-')}"
    result = _run_role(
        conn,
        "create",
        role_name,
        "--mode",
        "no-delete",
        "--collections",
        spelling,
        "--right",
        "$tools:assistant",
    )
    assert result.exit_code == 0, result.output
    doc = _stored(conn, role_name)
    assert doc["mode"] == "no-delete"
    assert doc["collections"] == "non_sensitive"
    assert "$tools:assistant" in doc["rights"]


def test_presets_and_list_output(conn: Connection) -> None:
    strict = _run_role(
        conn, "create", "strict", "--preset", "read-only-strict"
    )
    assert strict.exit_code == 0, strict.output
    doc = _stored(conn, "strict")
    assert doc["mode"] == "read-only"
    assert doc["collections"] == "all"
    assert set(doc["rights"]) == {"read", "aggregate"}

    listed = _run_role(conn, "list")
    assert listed.exit_code == 0, listed.output
    assert "strict" in listed.output
    assert "admin" in listed.output


async def test_notebook_login_binding_on_role() -> None:
    async with scratch_database("acc_role_nb_login") as db:
        accounts = Accounts(db)
        await accounts._start()
        role = AccessRole(
            name="analysts",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="analysts",
        )
        await accounts.create_role(role)
        await accounts.set_role_notebook_login("analysts", "nb_reader")
        updated = await accounts.get_role("analysts")
        assert updated.notebook_login == "nb_reader"


def test_cli_role_delete_and_missing_role_refusal(conn: Connection) -> None:
    assert (
        _run_role(conn, "create", "temp", "--preset", "viewer").exit_code == 0
    )
    removed = _run_role(conn, "delete", "temp")
    assert removed.exit_code == 0, removed.output
    again = _run_role(conn, "delete", "temp")
    assert again.exit_code != 0


def test_role_create_on_a_taken_name_is_refused_and_changes_nothing(
    conn: Connection,
) -> None:
    first = _run_role(conn, "create", "ops", "--mode", "read-only")
    assert first.exit_code == 0, first.output
    again = _run_role(conn, "create", "ops", "--mode", "full")
    assert again.exit_code != 0
    assert "the role ops already exists" in again.output
    assert "Add --replace to change it." in again.output
    assert _stored(conn, "ops")["mode"] == "read-only"


def test_role_create_with_replace_changes_the_stored_role(
    conn: Connection,
) -> None:
    _run_role(conn, "create", "ops", "--mode", "read-only")
    changed = _run_role(conn, "create", "ops", "--mode", "full", "--replace")
    assert changed.exit_code == 0, changed.output
    assert "Role ops saved." in changed.output
    assert _stored(conn, "ops")["mode"] == "full"


def test_role_create_with_replace_makes_a_new_role_too(
    conn: Connection,
) -> None:
    made = _run_role(conn, "create", "ops", "--mode", "full", "--replace")
    assert made.exit_code == 0, made.output
    assert _stored(conn, "ops")["mode"] == "full"
