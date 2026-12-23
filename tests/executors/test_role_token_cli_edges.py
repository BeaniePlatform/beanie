"""Feature tests for Stage 3 typed, repeatable role and token CLI edges."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo import AsyncMongoClient, MongoClient

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import TokenLimit
from beanie.executors._accounts import role_group, token_group, user_group
from beanie.executors._common import Connection
from beanie.platform.access._accounts import Accounts
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.feature


@pytest.fixture
def conn() -> Iterator[Connection]:
    name = unique_database_name("cli_edges")
    dsn = server_dsn()
    client: MongoClient[Any] = MongoClient(dsn)
    try:
        yield Connection(dsn, None, None, name, 5000, "_beanie_admin")
    finally:
        client.drop_database(name)
        client.close()


def _run(group: Any, conn: Connection, *args: str) -> Any:
    return CliRunner().invoke(group, list(args), obj=conn)


def _stored_role(conn: Connection, name: str) -> dict[str, Any] | None:
    assert conn.database is not None
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        return client[conn.database][f"{conn.collection}_roles"].find_one(
            {"name": name}
        )
    finally:
        client.close()


def test_role_create_selected_with_select_and_exclude_matchers(
    conn: Connection,
) -> None:
    result = _run(
        role_group,
        conn,
        "create",
        "support",
        "--mode",
        "no-delete",
        "--collections",
        "selected",
        "--select-name",
        "Customer",
        "--select-prefix",
        "Order",
        "--exclude-name",
        "OrderDraft",
        "--exclude-prefix",
        "OrderTest",
    )
    assert result.exit_code == 0, result.output
    doc = _stored_role(conn, "support")
    assert doc is not None
    assert doc["mode"] == "no-delete"
    assert doc["collections"] == "selected"
    assert doc["select"] == [{"name": "Customer"}, {"prefix": "Order"}]
    assert doc["exclude"] == [
        {"name": "OrderDraft"},
        {"prefix": "OrderTest"},
    ]

    listed = _run(role_group, conn, "list")
    assert listed.exit_code == 0, listed.output
    assert "support" in listed.output
    assert "collections selected" in listed.output
    assert "Customer" in listed.output
    assert "Order" in listed.output
    assert "OrderDraft" in listed.output
    assert "OrderTest" in listed.output


def test_role_create_non_sensitive_with_excludes_and_right_notebook_and_login(
    conn: Connection,
) -> None:
    result = _run(
        role_group,
        conn,
        "create",
        "analysts",
        "--mode",
        "read-only",
        "--collections",
        "non-sensitive",
        "--exclude-name",
        "Salary",
        "--exclude-prefix",
        "audit",
        "--right",
        Right.NOTEBOOK.value,
        "--notebook-login",
        "analysts",
    )
    assert result.exit_code == 0, result.output
    doc = _stored_role(conn, "analysts")
    assert doc is not None
    assert doc["mode"] == "read-only"
    assert doc["collections"] == "non_sensitive"
    assert doc["exclude"] == [{"name": "Salary"}, {"prefix": "audit"}]
    assert Right.NOTEBOOK.value in doc["rights"]
    assert doc["notebook_login"] == "analysts"


def test_role_create_preset_guest_with_select_matchers_and_refusal_without(
    conn: Connection,
) -> None:
    missing = _run(
        role_group, conn, "create", "guest_empty", "--preset", "guest"
    )
    assert missing.exit_code != 0
    assert "Traceback" not in missing.output
    assert "--select-name" in missing.output
    assert "--select-prefix" in missing.output
    assert _stored_role(conn, "guest_empty") is None

    ok = _run(
        role_group,
        conn,
        "create",
        "guest_orders",
        "--preset",
        "guest",
        "--select-name",
        "orders",
        "--select-prefix",
        "invoice_",
    )
    assert ok.exit_code == 0, ok.output
    doc = _stored_role(conn, "guest_orders")
    assert doc is not None
    assert doc["mode"] == "read-only"
    assert doc["collections"] == "selected"
    assert doc["select"] == [{"name": "orders"}, {"prefix": "invoice_"}]
    assert set(doc["rights"]) == {Right.READ.value}

    viewer_selected = _run(
        role_group,
        conn,
        "create",
        "viewer_orders",
        "--preset",
        "viewer",
        "--collections",
        "selected",
        "--select-name",
        "orders",
    )
    assert viewer_selected.exit_code == 0, viewer_selected.output
    vdoc = _stored_role(conn, "viewer_orders")
    assert vdoc is not None
    assert vdoc["mode"] == "read-only"
    assert vdoc["collections"] == "selected"
    assert vdoc["select"] == [{"name": "orders"}]
    assert Right.READ.value in vdoc["rights"]
    assert Right.QUERY.value in vdoc["rights"]

    guest_all = _run(
        role_group,
        conn,
        "create",
        "guest_all",
        "--preset",
        "guest",
        "--collections",
        "all",
    )
    assert guest_all.exit_code == 0, guest_all.output
    gdoc = _stored_role(conn, "guest_all")
    assert gdoc is not None
    assert gdoc["collections"] == "all"
    assert gdoc["select"] == []
    assert set(gdoc["rights"]) == {Right.READ.value}


def test_role_create_refuses_invalid_collection_and_matcher_combinations(
    conn: Connection,
) -> None:
    no_matchers = _run(
        role_group,
        conn,
        "create",
        "bad_selected",
        "--mode",
        "read-only",
        "--collections",
        "selected",
    )
    assert no_matchers.exit_code != 0
    assert "--select-name" in no_matchers.output
    assert "--select-prefix" in no_matchers.output
    assert _stored_role(conn, "bad_selected") is None

    with_all = _run(
        role_group,
        conn,
        "create",
        "bad_all",
        "--mode",
        "read-only",
        "--collections",
        "all",
        "--select-name",
        "orders",
    )
    assert with_all.exit_code != 0
    assert "selected" in with_all.output.lower()
    assert _stored_role(conn, "bad_all") is None

    with_non_sensitive = _run(
        role_group,
        conn,
        "create",
        "bad_ns",
        "--mode",
        "read-only",
        "--collections",
        "non-sensitive",
        "--select-prefix",
        "ord",
    )
    assert with_non_sensitive.exit_code != 0
    assert "selected" in with_non_sensitive.output.lower()
    assert _stored_role(conn, "bad_ns") is None

    empty_name = _run(
        role_group,
        conn,
        "create",
        "bad_empty",
        "--mode",
        "read-only",
        "--collections",
        "selected",
        "--select-name",
        "",
    )
    assert empty_name.exit_code != 0
    assert "Traceback" not in empty_name.output
    assert "empty" in empty_name.output.lower()

    empty_prefix = _run(
        role_group,
        conn,
        "create",
        "bad_empty_prefix",
        "--mode",
        "read-only",
        "--exclude-prefix",
        "",
    )
    assert empty_prefix.exit_code != 0
    assert "Traceback" not in empty_prefix.output
    assert "empty" in empty_prefix.output.lower()

    duplicate_collections = _run(
        role_group,
        conn,
        "create",
        "bad_dup_cols",
        "--mode",
        "read-only",
        "--collections",
        "all",
        "--collections",
        "non-sensitive",
    )
    assert duplicate_collections.exit_code != 0
    assert "Traceback" not in duplicate_collections.output
    assert "one value" in duplicate_collections.output.lower()
    assert _stored_role(conn, "bad_dup_cols") is None


def test_role_create_removes_legacy_flags_and_updates_help_and_login_hint(
    conn: Connection,
) -> None:
    for removed_args in (
        ("--mode", "read-only", "--admin"),
        ("--mode", "read-only", "--notebook-direct", "--notebook-login", "nb"),
        ("--grant", "orders:view"),
        ("--mode", "read-only", "--allow", "orders"),
        ("--mode", "read-only", "--except", "orders"),
    ):
        result = _run(role_group, conn, "create", "legacy", *removed_args)
        assert result.exit_code != 0, removed_args
        assert "No such option" in result.output, (removed_args, result.output)

    help_result = _run(role_group, conn, "create", "--help")
    assert help_result.exit_code == 0, help_result.output
    for kept in (
        "--mode",
        "--preset",
        "--collections",
        "--select-name",
        "--select-prefix",
        "--exclude-name",
        "--exclude-prefix",
        "--right",
        "--notebook-login",
    ):
        assert kept in help_result.output
    for gone in (
        "--admin",
        "--notebook-direct",
        "--grant",
        "--allow",
        "--except",
    ):
        assert gone not in help_result.output

    login_without_right = _run(
        role_group,
        conn,
        "create",
        "plain",
        "--mode",
        "read-only",
        "--notebook-login",
        "analysts",
    )
    assert login_without_right.exit_code != 0
    assert "Traceback" not in login_without_right.output
    assert Right.NOTEBOOK.value in login_without_right.output
    assert "--notebook-direct" not in login_without_right.output


def test_role_create_refuses_unknown_and_legacy_right_strings_with_hint(
    conn: Connection,
) -> None:
    legacy_grant = _run(
        role_group,
        conn,
        "create",
        "bad_right_role",
        "--mode",
        "read-only",
        "--right",
        "orders:view",
    )
    assert legacy_grant.exit_code != 0
    assert "Traceback" not in legacy_grant.output
    assert "orders:view" in legacy_grant.output
    assert "--select-name" in legacy_grant.output
    assert Right.READ.value in legacy_grant.output
    assert _stored_role(conn, "bad_right_role") is None

    legacy_named = _run(
        role_group,
        conn,
        "create",
        "bad_right_role",
        "--mode",
        "read-only",
        "--right",
        "admin:approve",
    )
    assert legacy_named.exit_code != 0
    assert "Traceback" not in legacy_named.output
    assert "admin:approve" in legacy_named.output
    assert Right.APPROVE_ACCOUNTS.value in legacy_named.output
    assert _stored_role(conn, "bad_right_role") is None


def test_token_create_with_scope_and_select_matchers_persists_limit(
    conn: Connection,
) -> None:
    made_role = _run(
        role_group,
        conn,
        "create",
        "support",
        "--mode",
        "no-delete",
        "--collections",
        "all",
    )
    assert made_role.exit_code == 0, made_role.output
    made_user = _run(user_group, conn, "create", "ana", "--role", "support")
    assert made_user.exit_code == 0, made_user.output

    tok = _run(
        token_group,
        conn,
        "create",
        "ana",
        "--name",
        "cli",
        "--scope",
        "read-only",
        "--scope",
        "read",
        "--select-name",
        "Customer",
        "--select-prefix",
        "Order",
    )
    assert tok.exit_code == 0, tok.output
    assert "read-only" in tok.output
    assert "read" in tok.output
    assert "Customer" in tok.output
    assert "Order..." in tok.output

    async def _read_tokens() -> list[Any]:
        assert conn.database is not None
        client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
        try:
            accounts = Accounts(client[conn.database], conn.collection)
            await accounts._start()
            return list(await accounts.tokens("ana"))
        finally:
            await client.close()

    tokens = asyncio.run(_read_tokens())
    assert len(tokens) == 1
    assert tokens[0].limit == TokenLimit(
        mode=Mode.READ_ONLY,
        rights=frozenset({Right.READ}),
        collections=(Name("Customer"), Prefix("Order")),
    )

    listed = _run(token_group, conn, "list", "ana")
    assert listed.exit_code == 0, listed.output
    assert "cli" in listed.output
    assert "Customer" in listed.output
    assert "Order..." in listed.output


def test_token_create_refuses_duplicate_mode_non_data_scope_and_removed_flags(
    conn: Connection,
) -> None:
    made_role = _run(
        role_group,
        conn,
        "create",
        "support",
        "--mode",
        "full",
        "--collections",
        "all",
    )
    assert made_role.exit_code == 0, made_role.output
    made_user = _run(user_group, conn, "create", "ana", "--role", "support")
    assert made_user.exit_code == 0, made_user.output

    two_modes = _run(
        token_group,
        conn,
        "create",
        "ana",
        "--name",
        "cli",
        "--scope",
        "read-only",
        "--scope",
        "no-delete",
    )
    assert two_modes.exit_code != 0
    assert "Traceback" not in two_modes.output
    assert "one mode" in two_modes.output.lower()
    assert "no such option" not in two_modes.output.lower()

    non_data = _run(
        token_group,
        conn,
        "create",
        "ana",
        "--name",
        "cli",
        "--scope",
        Right.NOTEBOOK.value,
    )
    assert non_data.exit_code != 0
    assert "Traceback" not in non_data.output
    assert "there is no user" not in non_data.output.lower()
    assert "no such option" not in non_data.output.lower()
    assert Right.NOTEBOOK.value in non_data.output
    assert Right.READ.value in non_data.output

    for bad_scope in ("orders:read", "bogus"):
        bad = _run(
            token_group,
            conn,
            "create",
            "ana",
            "--name",
            "cli",
            "--scope",
            bad_scope,
        )
        assert bad.exit_code != 0, bad_scope
        assert "Traceback" not in bad.output
        assert "no such option" not in bad.output.lower()
        assert bad_scope in bad.output
        assert "read-only" in bad.output
        assert Right.READ.value in bad.output

    for empty_flag in ("--select-name", "--select-prefix"):
        empty = _run(
            token_group,
            conn,
            "create",
            "ana",
            "--name",
            "cli",
            empty_flag,
            "",
        )
        assert empty.exit_code != 0, empty_flag
        assert "Traceback" not in empty.output
        assert "no such option" not in empty.output.lower()
        assert "empty" in empty.output.lower()

    for removed_args in (
        ("--mode", "read-only"),
        ("--right", "read"),
        ("--role", "support"),
        ("--rights-file", "rights.txt"),
    ):
        result = _run(
            token_group,
            conn,
            "create",
            "ana",
            "--name",
            "cli",
            *removed_args,
        )
        assert result.exit_code != 0, removed_args
        assert "No such option" in result.output, (removed_args, result.output)

    help_result = _run(token_group, conn, "create", "--help")
    assert help_result.exit_code == 0, help_result.output
    for kept in ("--scope", "--select-name", "--select-prefix", "--expires"):
        assert kept in help_result.output
    for gone in ("--mode", "--right", "--role", "--rights-file"):
        assert gone not in help_result.output


def test_account_cli_errors_print_each_hint_once_and_past_expiry_creates_no_token(
    conn: Connection,
) -> None:
    made_role = _run(
        role_group,
        conn,
        "create",
        "support",
        "--mode",
        "read-only",
        "--collections",
        "all",
    )
    assert made_role.exit_code == 0, made_role.output
    made_user = _run(user_group, conn, "create", "ana", "--role", "support")
    assert made_user.exit_code == 0, made_user.output

    bad_scope = _run(
        token_group,
        conn,
        "create",
        "ana",
        "--name",
        "cli",
        "--scope",
        "bogus",
    )
    assert bad_scope.exit_code != 0
    assert "'bogus' is not a token scope" in bad_scope.output
    assert bad_scope.output.count("A token only narrows modes") == 1

    bad_preset = _run(role_group, conn, "create", "other", "--preset", "bogus")
    assert bad_preset.exit_code != 0
    assert "there is no preset 'bogus'" in bad_preset.output
    assert "viewer" in bad_preset.output
    assert "analyst" in bad_preset.output
    assert bad_preset.output.count("Presets:") == 1

    duplicate_role = _run(
        role_group, conn, "create", "support", "--mode", "read-only"
    )
    assert duplicate_role.exit_code != 0
    assert "the role support already exists" in duplicate_role.output
    assert duplicate_role.output.count("Add --replace to change it.") == 1

    past_expiry = _run(
        token_group,
        conn,
        "create",
        "ana",
        "--name",
        "expired_cli",
        "--expires",
        "2020-01-01",
    )
    assert past_expiry.exit_code == 1, past_expiry.output
    assert "Traceback" not in past_expiry.output
    assert "2020-01-01" in past_expiry.output
    assert "already over" in past_expiry.output
    assert (
        past_expiry.output.count("Give today or a later date, or no expiry.")
        == 1
    )
    assert "Authorization: Bearer" not in past_expiry.output
    assert "cannot be read again" not in past_expiry.output

    listed = _run(token_group, conn, "list", "ana")
    assert listed.exit_code == 0, listed.output
    assert "ana has no tokens." in listed.output
