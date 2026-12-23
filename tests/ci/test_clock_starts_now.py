"""A test clock that starts on a fixed date in the past is a flaky test (#732).

The collections of tokens, sessions and the throttle have a TTL index on
`expires_at` (`expireAfterSeconds=0`). A row written with a fixed clock of
2026-01-01 is already expired in real time, so the server deletes it at the
next pass of its TTL monitor (every 60 seconds), in the middle of a test, and
the test fails now and then, more often in a long or loaded run. A test clock
starts at the real now (its rows expire in real time only when the test moves
the clock far ahead of the real time on purpose), or on a far day in the
future (`START` of tests/auth/conftest.py, the year 2090): the rows of such a
clock are never reached by the TTL monitor during a run (#985, #986). Only a
fixed date that is already past, or is this year, is refused.
"""

import re
from datetime import UTC, datetime

from tests.support.process import REPOSITORY

AUTH_TESTS = REPOSITORY / "tests" / "auth"
FIXED_START = re.compile(
    r"^\s*(?:START|NOW)\s*=\s*datetime\(\s*(20\d\d)"
    r"|self\.now\s*=\s*datetime\(\s*(20\d\d)",
    re.M,
)


def _past_or_this_year(text: str) -> bool:
    """A fixed start whose year is not in the future: its rows expire."""
    this_year = datetime.now(UTC).year
    return any(
        int(year) <= this_year
        for match in FIXED_START.finditer(text)
        for year in match.groups()
        if year
    )


def test_no_auth_test_clock_starts_on_a_fixed_date():
    found = sorted(
        path.relative_to(AUTH_TESTS.parent).as_posix()
        for path in AUTH_TESTS.rglob("*.py")
        if _past_or_this_year(path.read_text(encoding="utf8"))
    )
    assert not found, found
