"""The edges that already hold: the farthest expiry, an expiry of today and the
longest history span are accepted. They pin the other side of the limits, so
that a fix of the refusals cannot cut them off.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator

import pytest

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.exceptions import AccessError, ModelAdminError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts, parse_expiry
from beanie.platform.access._journal import (
    Journal,
    journal_collection,
    parse_toml_ttl,
)
from beanie.platform.admin import ModelAdmin
from beanie.platform.admin._models import ModelCatalog
from tests.support.database import scratch_database

HISTORY_HINT = (
    'Use an ISO 8601 duration such as "P365D" or "P12W", '
    'or "forever" to keep the journal without expiry.'
)
pytestmark = pytest.mark.feature


class Invoice(Document):
    total: int = 0


# Far-future fixed date so MongoDB's background TTL monitor on AdminToken
# never deletes a test token before find_token() checks it.
TODAY = dt.date(2090, 11, 13)
NOW = dt.datetime(2090, 11, 13, 12, 0, tzinfo=dt.UTC)
VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights=frozenset({Right.READ, Right.QUERY}),
)


class _Clock:
    """The time of the test: it stays where the test puts it."""

    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> dt.datetime:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
async def accounts(clock: _Clock) -> AsyncIterator[Accounts]:
    async with scratch_database("acc_expiry_edge") as db:
        found = Accounts(db, clock=clock)
        await found._start()
        await found.create_role(VIEWER)
        await found.create_user(
            "ann", [VIEWER.name], password="a long password 1"
        )
        yield found


def test_the_farthest_expiry_is_36500_days_away() -> None:
    assert parse_expiry("36500d", TODAY) == TODAY + dt.timedelta(days=36500)
    assert parse_expiry("5214w", TODAY) == TODAY + dt.timedelta(days=36498)


def test_zero_days_is_today_and_a_valid_expiry() -> None:
    assert parse_expiry("0d", TODAY) == TODAY
    assert parse_expiry("0w", TODAY) == TODAY


def test_today_is_a_valid_expiry_date() -> None:
    assert parse_expiry("2090-11-13", TODAY) == TODAY


async def test_a_token_that_ends_today_works_until_the_day_is_over(
    accounts: Accounts, clock: _Clock
) -> None:
    secret, made = await accounts.create_token("ann", "today", expires=TODAY)
    assert made.expires == TODAY
    clock.now = dt.datetime(2090, 11, 13, 23, 59, 59, tzinfo=dt.UTC)
    found = await accounts.find_token(secret)
    assert found is not None
    assert found.name == "ann"
    clock.now = dt.datetime(2090, 11, 14, 0, 0, 0, tzinfo=dt.UTC)
    assert await accounts.find_token(secret) is None


async def test_a_token_with_the_farthest_expiry_is_made(
    accounts: Accounts,
) -> None:
    last = TODAY + dt.timedelta(days=36500)
    _, made = await accounts.create_token("ann", "far", expires=last)
    assert made.expires == last


async def test_the_longest_history_span_is_written_with_its_expiry() -> None:
    ttl = parse_toml_ttl("P36500D")
    assert ttl == dt.timedelta(days=36500)
    async with scratch_database("acc_ttl_edge") as db:
        journal = Journal(db, ttl=ttl)
        await journal.begin(
            action="update", collection="orders", doc_ids=[], detail={}
        )
        entry = await db[journal_collection("_beanie_admin")].find_one(
            {"security": False}
        )
    assert entry is not None
    assert entry["expires_at"] - entry["at"] == dt.timedelta(days=36500)


@pytest.mark.parametrize("text", ["soon", "1y"])
def test_a_history_span_that_is_no_duration_keeps_the_syntax_text(
    text: str,
) -> None:
    with pytest.raises(AccessError) as refused:
        parse_toml_ttl(text)
    assert refused.value.args[0] == (
        f"history_ttl {text!r} is not a valid duration."
    )
    assert refused.value.beanie_hint == HISTORY_HINT


@pytest.mark.parametrize("bad", [dt.timedelta(0), dt.timedelta(days=-3)])
def test_a_model_with_a_span_that_is_not_positive_keeps_its_text(
    bad: dt.timedelta,
) -> None:
    class BrokenAdmin(ModelAdmin):
        history_ttl = bad

    with pytest.raises(ModelAdminError) as refused:
        ModelCatalog.build([Invoice], {Invoice: BrokenAdmin})
    assert refused.value.args[0] == (
        f"BrokenAdmin.history_ttl must be a positive timedelta or "
        f"Keep.FOREVER, got {bad!r}"
    )
    assert refused.value.beanie_hint == (
        "Pass a positive datetime.timedelta (for example "
        "timedelta(days=365)) or Keep.FOREVER."
    )
