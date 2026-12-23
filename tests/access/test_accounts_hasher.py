"""Accounts accepts a keyword-only `PasswordHasher`, and `AdminConfig` and
`McpConfig` carry the same field without exposing it in repr, dump, or schema.
"""

from __future__ import annotations

import inspect

import pytest

from beanie._odm.privileges import Privileges
from beanie.auth import ADMINISTRATOR
from beanie.auth._passwords import PasswordHasher
from beanie.exceptions import AccessError
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._audit import LogAudit
from beanie.platform.admin._app import AdminConfig, AdminState
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp._runtime import McpConfig, Session
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class _CountingHasher(PasswordHasher):
    def __init__(self) -> None:
        super().__init__(min_length=4, scrypt_n=2**10)
        self.hashed = 0

    def hash(self, password: str) -> str:
        self.hashed += 1
        return super().hash(password)


async def test_accounts_use_the_hasher_they_are_given() -> None:
    async with scratch_database("acc_hasher") as db:
        hasher = _CountingHasher()
        accounts = Accounts(db, hasher=hasher)
        await accounts._start()
        await accounts.create_user(
            "ann", [ADMINISTRATOR.name], password="abcd"
        )
        assert hasher.hashed >= 1
        assert accounts.auth.hasher is hasher


async def test_without_a_hasher_the_default_policy_stays() -> None:
    async with scratch_database("acc_defhash") as db:
        accounts = Accounts(db)
        await accounts._start()
        with pytest.raises(AccessError, match="at least 10 characters"):
            await accounts.create_user(
                "ann", [ADMINISTRATOR.name], password="abcd"
            )


def test_the_hasher_is_keyword_only() -> None:
    parameter = inspect.signature(Accounts).parameters["hasher"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is None


async def test_the_panel_passes_the_hasher_of_its_config_on() -> None:
    async with scratch_database("acc_admhash") as db:
        hasher = _CountingHasher()
        state = AdminState(config=AdminConfig(hasher=hasher), database=db)
        assert (await state.accounts()).auth.hasher is hasher


async def test_the_mcp_server_passes_the_hasher_of_its_config_on() -> None:
    async with scratch_database("acc_mcphash") as db:
        hasher = _CountingHasher()
        session = Session(
            db,
            Privileges(),
            LogAudit(),
            QueryStore(),
            McpConfig(hasher=hasher),
        )
        assert session.accounts.auth.hasher is hasher


def test_the_configs_do_not_print_or_dump_the_hasher() -> None:
    hasher = _CountingHasher()
    for config in (AdminConfig(hasher=hasher), McpConfig(hasher=hasher)):
        assert "_CountingHasher" not in repr(config)
        assert "hasher" not in config.model_dump()


def test_the_json_schema_of_the_configs_still_works() -> None:
    for config in (AdminConfig, McpConfig):
        schema = config.model_json_schema()
        assert "hasher" not in schema["properties"]
