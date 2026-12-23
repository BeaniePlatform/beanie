"""Feature tests requiring --notebook-login on role create CLI when notebook right is granted."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo import MongoClient

from beanie._rights import Right
from beanie.executors._accounts import role_group
from beanie.executors._common import Connection
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.feature


@pytest.fixture
def conn() -> Iterator[Connection]:
    name = unique_database_name("role_nb_cli")
    dsn = server_dsn()
    client: MongoClient[Any] = MongoClient(dsn)
    try:
        yield Connection(dsn, None, None, name, 5000, "_beanie_admin")
    finally:
        client.drop_database(name)
        client.close()


def _run_role(conn: Connection, *args: str) -> Any:
    return CliRunner().invoke(role_group, list(args), obj=conn)


def _stored_role(conn: Connection, name: str) -> dict[str, Any] | None:
    assert conn.database is not None
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        return client[conn.database][f"{conn.collection}_roles"].find_one(
            {"name": name}
        )
    finally:
        client.close()


def test_role_create_with_notebook_direct_requires_notebook_login_and_accepts_valid(
    conn: Connection,
) -> None:
    missing = _run_role(
        conn,
        "create",
        "analysts",
        "--mode",
        "read-only",
        "--right",
        Right.NOTEBOOK.value,
    )
    assert missing.exit_code != 0
    assert "--notebook-login" in missing.output
    assert _stored_role(conn, "analysts") is None

    empty = _run_role(
        conn,
        "create",
        "analysts",
        "--mode",
        "read-only",
        "--right",
        Right.NOTEBOOK.value,
        "--notebook-login",
        "",
    )
    assert empty.exit_code != 0
    assert "login" in empty.output.lower()
    assert _stored_role(conn, "analysts") is None

    ok = _run_role(
        conn,
        "create",
        "analysts",
        "--mode",
        "read-only",
        "--right",
        Right.NOTEBOOK.value,
        "--notebook-login",
        "analysts",
    )
    assert ok.exit_code == 0, ok.output
    doc = _stored_role(conn, "analysts")
    assert doc is not None
    assert doc["notebook_login"] == "analysts"
    assert Right.NOTEBOOK.value in doc["rights"]


def test_role_create_with_right_notebook_requires_notebook_login(
    conn: Connection,
) -> None:
    result = _run_role(
        conn,
        "create",
        "analysts",
        "--mode",
        "read-only",
        "--right",
        Right.NOTEBOOK.value,
    )
    assert result.exit_code != 0
    assert "--notebook-login" in result.output
    assert _stored_role(conn, "analysts") is None


def test_role_create_help_states_notebook_login_is_required_without_server_fallback(
    conn: Connection,
) -> None:
    result = _run_role(conn, "create", "--help")
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    assert "--notebook-login" in flat
    login_help = flat.split("--notebook-login", 1)[1].split("--for-tokens", 1)[
        0
    ]
    assert "uses the login of the server" not in login_help.lower()
    assert "required" in login_help.lower()


def test_role_create_preset_viewer_with_notebook_direct_and_login(
    conn: Connection,
) -> None:
    result = _run_role(
        conn,
        "create",
        "viewer_nb",
        "--preset",
        "viewer",
        "--right",
        Right.NOTEBOOK.value,
        "--notebook-login",
        "analysts",
    )
    assert result.exit_code == 0, result.output
    doc = _stored_role(conn, "viewer_nb")
    assert doc is not None
    assert doc["notebook_login"] == "analysts"
    assert Right.NOTEBOOK.value in doc["rights"]


def test_role_create_refuses_notebook_login_without_notebook_right(
    conn: Connection,
) -> None:
    result = _run_role(
        conn,
        "create",
        "plain",
        "--mode",
        "read-only",
        "--notebook-login",
        "analysts",
    )
    assert result.exit_code != 0
    assert Right.NOTEBOOK.value in result.output
    assert _stored_role(conn, "plain") is None
