"""The page docs/batteries/mcp.md says how far a history span and a token
expiry may reach, and the code does what the sentences say."""

import datetime as dt

import pytest

from beanie.exceptions import AccessError
from beanie.platform.access._accounts import parse_expiry
from beanie.platform.access._journal import parse_toml_ttl
from tests.support.process import REPOSITORY

PAGE = " ".join(
    (REPOSITORY / "docs" / "batteries" / "mcp-server.md")
    .read_text("utf-8")
    .split()
)
SPAN = (
    "A `history_ttl` longer than 36500 days (`P36500D`) is refused when the "
    "server starts: write `forever` to keep the journal without expiry."
)
EXPIRY = (
    "`--expires` takes a day that is not before today and at most 36500 "
    "days away; a date in the past or too far away is refused and no token "
    "is made."
)
TODAY = dt.date(2026, 11, 13)


def test_the_page_says_each_limit_once():
    assert PAGE.count(SPAN) == 1
    assert PAGE.count(EXPIRY) == 1


def test_a_history_span_of_36500_days_is_kept_and_one_more_is_refused():
    assert parse_toml_ttl("P36500D") == dt.timedelta(days=36500)
    with pytest.raises(AccessError, match="longer than 36500 days"):
        parse_toml_ttl("P36501D")


def test_an_expiry_of_today_or_36500_days_is_kept_and_beyond_is_refused():
    assert parse_expiry("36500d", TODAY) == TODAY + dt.timedelta(days=36500)
    assert parse_expiry("2026-11-13", TODAY) == TODAY
    for text in ("36501d", "2026-11-12"):
        with pytest.raises(AccessError):
            parse_expiry(text, TODAY)
