"""An expiry or a history span the machine cannot hold, or a token that ends
before it starts, is refused with a text and a hint: never a raw
`OverflowError`, never a token that is stored already dead, never a journal
that starts and then refuses every write.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from click.testing import CliRunner
from pydantic import ValidationError
from pymongo import MongoClient

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.exceptions import AccessError, ModelAdminError
from beanie.executors._accounts import role_group, token_group, user_group
from beanie.executors._common import Connection
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts, parse_expiry
from beanie.platform.access._collection_rules import read_collection_tables
from beanie.platform.access._journal import parse_toml_ttl
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.platform.admin._models import ModelCatalog
from beanie.platform.mcp._runtime import McpConfig
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature

TODAY = dt.date(2026, 11, 13)
NOW = dt.datetime(2026, 11, 13, 12, 0, tzinfo=dt.UTC)
TOO_FAR = "an expiry can be at most 36500 days away"
TOO_FAR_HINT = "Give an earlier date, or no expiry."
LIMIT_HINT = (
    'Use at most "P36500D", or "forever" to keep the journal without expiry.'
)
HUGE = dt.timedelta(days=99999999)


class Invoice(Document):
    total: int = 0


VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights=frozenset({Right.READ, Right.QUERY}),
)


def _clock() -> dt.datetime:
    return NOW


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_expiry") as db:
        found = Accounts(db, clock=_clock)
        await found._start()
        await found.create_role(VIEWER)
        await found.create_user(
            "ann", [VIEWER.name], password="a long password 1"
        )
        yield found


@pytest.fixture
def conn() -> Iterator[Connection]:
    name = unique_database_name("expiry_cli")
    dsn = server_dsn()
    client: MongoClient[Any] = MongoClient(dsn)
    try:
        yield Connection(dsn, None, None, name, 5000, "_beanie_admin")
    finally:
        client.drop_database(name)
        client.close()


# ------------------------------------------------------------- parse_expiry


@pytest.mark.parametrize(
    "text",
    [
        "999999999999d",
        "99999999d",
        "36501d",
        "5215w",
        "9999-12-31",
        "9" * 5000 + "d",
        "9" * 5000 + "w",
    ],
)
def test_an_expiry_too_far_away_is_refused_with_a_hint(text: str) -> None:
    with pytest.raises(AccessError) as refused:
        parse_expiry(text, TODAY)
    assert refused.value.args[0] == TOO_FAR
    assert refused.value.beanie_hint == TOO_FAR_HINT


def test_leading_zeros_are_no_reason_to_refuse_an_expiry() -> None:
    assert parse_expiry("0" * 5000 + "2d", TODAY) == TODAY + dt.timedelta(
        days=2
    )


def test_a_date_before_today_is_refused_with_a_hint() -> None:
    with pytest.raises(AccessError) as refused:
        parse_expiry("2026-11-12", TODAY)
    assert refused.value.args[0] == "the expiry 2026-11-12 is already over"
    assert (
        refused.value.beanie_hint
        == "Give today or a later date, or no expiry."
    )


# ------------------------------------------------------------- create_token


async def test_a_token_with_a_date_in_the_past_is_not_made(
    accounts: Accounts,
) -> None:
    with pytest.raises(AccessError) as refused:
        await accounts.create_token("ann", "old", expires=dt.date(2020, 1, 1))
    assert refused.value.args[0] == "the expiry 2020-01-01 is already over"
    assert (
        refused.value.beanie_hint
        == "Give today or a later date, or no expiry."
    )
    assert await accounts.tokens("ann") == []


async def test_a_token_with_the_last_date_of_the_calendar_is_not_made(
    accounts: Accounts,
) -> None:
    with pytest.raises(AccessError) as refused:
        await accounts.create_token(
            "ann", "forever", expires=dt.date(9999, 12, 31)
        )
    assert refused.value.args[0] == TOO_FAR
    assert refused.value.beanie_hint == TOO_FAR_HINT
    assert await accounts.tokens("ann") == []


@pytest.mark.parametrize("days", [36501])
async def test_a_token_expiry_beyond_the_limit_is_not_made(
    accounts: Accounts, days: int
) -> None:
    with pytest.raises(AccessError) as refused:
        await accounts.create_token(
            "ann", "far", expires=TODAY + dt.timedelta(days=days)
        )
    assert refused.value.args[0] == TOO_FAR
    assert refused.value.beanie_hint == TOO_FAR_HINT
    assert await accounts.tokens("ann") == []


# --------------------------------------------------------------- the command


def _command_user(conn: Connection) -> None:
    made_role = CliRunner().invoke(
        role_group,
        ["create", "support", "--mode", "read-only", "--collections", "all"],
        obj=conn,
    )
    assert made_role.exit_code == 0, made_role.output
    made_user = CliRunner().invoke(
        user_group, ["create", "ann", "--role", "support"], obj=conn
    )
    assert made_user.exit_code == 0, made_user.output


@pytest.mark.parametrize(
    "expires, message, hint",
    [
        (
            "2020-01-01",
            "the expiry 2020-01-01 is already over",
            "Give today or a later date, or no expiry.",
        ),
        ("99999999d", TOO_FAR, TOO_FAR_HINT),
    ],
)
def test_the_command_refuses_a_bad_expiry_and_prints_no_secret(
    conn: Connection, expires: str, message: str, hint: str
) -> None:
    _command_user(conn)
    result = CliRunner().invoke(
        token_group,
        ["create", "ann", "--name", "cli", "--expires", expires],
        obj=conn,
    )
    assert result.exit_code != 0, result.output
    assert result.output == f"Error: {message}. {hint}\n"
    listed = CliRunner().invoke(token_group, ["list", "ann"], obj=conn)
    assert listed.exit_code == 0, listed.output
    assert listed.output == "ann has no tokens.\n"


# ------------------------------------------------------------- history spans


@pytest.mark.parametrize("text", ["P99999999D", "P999999999D", "P36501D"])
def test_a_history_span_beyond_the_limit_names_the_limit(text: str) -> None:
    with pytest.raises(AccessError) as refused:
        parse_toml_ttl(text)
    assert refused.value.args[0] == (
        f"history_ttl {text!r} is longer than 36500 days."
    )
    assert refused.value.beanie_hint == LIMIT_HINT


def test_a_collection_table_with_a_span_beyond_the_limit_is_refused() -> None:
    with pytest.raises(AccessError) as refused:
        read_collection_tables({"orders": {"history_ttl": "P99999999D"}})
    assert refused.value.args[0] == (
        "the config: [collections.orders] history_ttl 'P99999999D' is "
        "longer than 36500 days."
    )
    assert refused.value.beanie_hint == LIMIT_HINT


# ------------------------------------------------------- the Python settings


@pytest.mark.parametrize("config", [AdminConfig, McpConfig])
def test_a_config_with_a_span_beyond_the_limit_is_a_pydantic_error(
    config: Any,
) -> None:
    with pytest.raises(ValidationError) as refused:
        config(history_ttl=HUGE)
    first = refused.value.errors()[0]
    assert first["loc"] == ("history_ttl", "timedelta")
    assert first["type"] == "less_than_equal"
    assert first["msg"] == "Input should be less than or equal to 36500 days"


def test_a_model_with_a_span_beyond_the_limit_is_refused_with_a_hint() -> None:
    class HugeAdmin(ModelAdmin):
        history_ttl = HUGE

    with pytest.raises(ModelAdminError) as refused:
        ModelCatalog.build([Invoice], {Invoice: HugeAdmin})
    assert refused.value.args[0] == (
        f"HugeAdmin.history_ttl must be at most 36500 days, got {HUGE!r}"
    )
    assert refused.value.beanie_hint == (
        "Pass a timedelta of at most 36500 days (for example "
        "timedelta(days=365)) or Keep.FOREVER."
    )
