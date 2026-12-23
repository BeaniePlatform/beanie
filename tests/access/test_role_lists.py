"""Users hold a list of roles across `Accounts` and the CLI, with validation of
bare text, empty lists, duplicates, deleted roles, and multi-role merge."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo import MongoClient
from pymongo.database import Database

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError, RoleNotFoundError
from beanie.executors.cli import cli
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature

PASSWORD = "a-long-password-for-ann-roles"

SUPPORT = AccessRole(
    name="support",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY},
)
AUDITOR = AccessRole(
    name="auditor",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.HISTORY},
)


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_role_list") as db:
        found = Accounts(db)
        await found._start()
        await found.create_role(SUPPORT)
        await found.create_role(AUDITOR)
        yield found


async def _lose_the_role(accounts: Accounts, name: str) -> None:
    role = await accounts._models.role.find_one({"name": name})
    assert role is not None
    await role.delete()


def _one_warning(caplog: pytest.LogCaptureFixture, *words: str) -> None:
    lines = [
        r.getMessage()
        for r in caplog.records
        if r.name == "beanie.platform.access" and r.levelno >= logging.WARNING
    ]
    assert len(lines) == 1, lines
    for word in words:
        assert word in lines[0], lines[0]


def _giving(accounts: Accounts, call: str, roles: Any) -> Any:
    if call == "create_user":
        return accounts.create_user("ann", roles)
    return accounts.set_roles("bob", roles)


async def test_a_person_is_made_with_a_list_of_roles(
    accounts: Accounts,
) -> None:
    made = await accounts.create_user("ann", [SUPPORT.name, AUDITOR.name])
    assert made.roles == ("support", "auditor")
    assert (await accounts.get_user("ann")).roles == ("support", "auditor")
    assert [u.roles for u in await accounts.users()] == [
        ("support", "auditor")
    ]

    solo = await accounts.create_user("ben", [SUPPORT.name])
    assert solo.roles == ("support",)


@pytest.mark.parametrize("call", ["create_user", "set_roles"])
async def test_a_bare_text_is_refused_with_a_hint(
    accounts: Accounts, call: str
) -> None:
    await accounts.create_user("bob", [SUPPORT.name])
    with pytest.raises(AccessError) as caught:
        await _giving(accounts, call, "support")
    assert (
        caught.value.beanie_hint
        == "Give a list of role names: roles=['support']."
    )
    assert (await accounts.get_user("bob")).roles == ("support",)
    assert "ann" not in {u.name for u in await accounts.users()}


@pytest.mark.parametrize("call", ["create_user", "set_roles"])
async def test_no_role_at_all_is_refused(
    accounts: Accounts, call: str
) -> None:
    await accounts.create_user("bob", [SUPPORT.name])
    with pytest.raises(AccessError) as caught:
        await _giving(accounts, call, [])
    assert caught.value.message == "a person needs at least one role"
    assert (
        caught.value.beanie_hint
        == "Give a list of role names: roles=['support']."
    )
    assert (await accounts.get_user("bob")).roles == ("support",)


async def test_unknown_role_creates_nobody_and_set_roles_replaces_list(
    accounts: Accounts,
) -> None:
    with pytest.raises(RoleNotFoundError):
        await accounts.create_user("ann", [SUPPORT.name, "nobody-knows"])
    assert await accounts.users() == []

    await accounts.create_user("ann", [SUPPORT.name, AUDITOR.name])
    await accounts.set_roles("ann", [ADMINISTRATOR.name])
    assert (await accounts.get_user("ann")).roles == ("admin",)
    doc = await accounts._find("ann")
    assert doc is not None
    assert doc.roles == ["admin"]


@pytest.mark.parametrize(
    "call",
    [
        lambda a: a.create_user("ann", [SUPPORT.name, SUPPORT.name]),
        lambda a: a.set_roles(
            "bob", [SUPPORT.name, AUDITOR.name, SUPPORT.name]
        ),
    ],
)
async def test_a_role_named_twice_is_refused_with_its_name(
    accounts: Accounts, call: Any
) -> None:
    await accounts.create_user("bob", [AUDITOR.name])
    with pytest.raises(AccessError) as caught:
        await call(accounts)
    assert "support" in caught.value.message
    assert "twice" in caught.value.message
    assert caught.value.beanie_hint == "Give each role once."
    assert "ann" not in {u.name for u in await accounts.users()}
    assert (await accounts.get_user("bob")).roles == ("auditor",)


async def test_deleted_role_logs_warning_and_unknown_credentials_stay_silent(
    accounts: Accounts, caplog: pytest.LogCaptureFixture
) -> None:
    await accounts.create_user("ann", [SUPPORT.name], password=PASSWORD)
    session_secret = await accounts.sign_in("ann", PASSWORD)
    assert session_secret is not None
    token_secret, _ = await accounts.create_token("ann", "ci")
    await accounts.set_roles("ann", [SUPPORT.name, AUDITOR.name])
    await _lose_the_role(accounts, "auditor")

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        assert await accounts.find_session(session_secret) is None
    _one_warning(caplog, "ann", "auditor")

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        assert await accounts.find_token(token_secret) is None
    _one_warning(caplog, "ann", "auditor")

    await accounts.create_user("solo", [SUPPORT.name], password=PASSWORD)
    solo_secret = await accounts.sign_in("solo", PASSWORD)
    assert solo_secret is not None
    await _lose_the_role(accounts, "support")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        assert await accounts.find_session(solo_secret) is None
    _one_warning(caplog, "solo", "support")

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        assert await accounts.find_session("nothing") is None
        assert await accounts.find_token("bmcp_nothing") is None
    assert [
        r for r in caplog.records if r.name == "beanie.platform.access"
    ] == []


@pytest.fixture
def sync_database() -> Iterator[Database[Any]]:
    name = unique_database_name("role_lists")
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        yield client[name]
    finally:
        client.drop_database(name)
        client.close()


def _command(database: Database[Any], *args: str) -> Any:
    return CliRunner().invoke(
        cli,
        [
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            database.name,
            *args,
        ],
    )


def test_cli_user_role_list_commands(sync_database: Database[Any]) -> None:
    assert (
        _command(
            sync_database, "role", "create", "viewer", "--preset", "viewer"
        ).exit_code
        == 0
    )
    assert (
        _command(
            sync_database, "role", "create", "editor", "--preset", "editor"
        ).exit_code
        == 0
    )
    made = _command(
        sync_database,
        "user",
        "create",
        "ann",
        "--role",
        "viewer",
        "--role",
        "editor",
    )
    assert made.exit_code == 0, made.output
    assert "viewer, editor" in made.output

    _command(sync_database, "user", "create", "bob", "--role", "viewer")
    listed = _command(sync_database, "user", "list")
    assert listed.exit_code == 0, listed.output
    assert "bob" in listed.output
    ann_line = next(
        line for line in listed.output.splitlines() if line.startswith("ann")
    )
    assert "viewer, editor" in ann_line, listed.output

    changed = _command(
        sync_database, "user", "role", "ann", "editor", "viewer"
    )
    assert changed.exit_code == 0, changed.output
    assert "editor, viewer" in _command(sync_database, "user", "list").output

    single = _command(sync_database, "user", "role", "ann", "editor")
    assert single.exit_code == 0, single.output
    ann_after = next(
        line
        for line in _command(sync_database, "user", "list").output.splitlines()
        if line.startswith("ann")
    )
    assert "editor" in ann_after
    assert "viewer" not in ann_after


def test_duplicate_role_in_cli_fails_before_connecting() -> None:
    for args in (
        ("user", "create", "ann", "--role", "viewer", "--role", "viewer"),
        ("user", "role", "ann", "editor", "editor"),
    ):
        result = CliRunner().invoke(
            cli,
            [
                "mcp",
                "--connection-string",
                "not-a-valid-connection-string",
                *args,
            ],
        )
        assert result.exit_code == 2, result.output
        assert "given twice" in result.output, result.output
        assert "Give each role once." in result.output, result.output
        assert "roles=[" not in result.output, result.output
