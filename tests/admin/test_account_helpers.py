"""Unit tests for account page date formatting and throttle settlement helpers."""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest

from beanie.platform.admin._account_pages import AccountPages, settled

pytestmark = pytest.mark.unit


def test_days_until_token_expiry_formatting() -> None:
    today = dt.date(2026, 11, 24)
    say = AccountPages.in_days
    assert say(None, dt.date(2026, 11, 20), today) == (
        "expired 20 Nov",
        "danger",
    )
    assert say(None, today, today) == ("today", "warn")
    assert say(None, dt.date(2026, 11, 25), today) == ("in 1 day", "warn")
    assert say(None, dt.date(2026, 12, 8), today) == ("in 14 days", "warn")
    assert say(None, dt.date(2026, 12, 9), today) == ("in 15 days", "muted")


def test_token_last_used_formatting() -> None:
    now = dt.datetime(2026, 11, 24, 12, 0)
    say = AccountPages.used_text
    assert say(None, None, now) == "never used"
    assert say(None, dt.datetime(2026, 11, 24, 9, 5), now) == "today, 09:05"
    assert (
        say(None, dt.datetime(2026, 11, 23, 23, 59), now) == "yesterday, 23:59"
    )
    assert say(None, dt.datetime(2026, 11, 1, 8, 0), now) == "1 Nov, 08:00"


async def test_settled_accepts_plain_value_or_awaitable() -> None:
    async def later() -> int:
        await asyncio.sleep(0)
        return 7

    assert await settled(3) == 3
    assert await settled(later()) == 7
