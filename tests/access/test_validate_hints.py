"""A filter with thousands of unknown field names is checked fast: only the first names get a hint."""

from __future__ import annotations

import time

import pytest

from beanie._modes import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._validate import validate_filter

pytestmark = pytest.mark.unit

READ = Policy(mode=Mode.READ_ONLY)
KNOWN = [f"customer_field_{number:03d}" for number in range(120)]
HINTED = 20


def _near_misses(count: int) -> dict[str, int]:
    """Unknown names, each close to one known name (the worst case)."""
    return {
        f"customer_field_{number % 120:03d}_{number}": 1
        for number in range(count)
    }


def test_nine_thousand_nine_hundred_unknown_names_are_checked_in_bounded_time() -> (
    None
):
    started = time.process_time()
    validate_filter(_near_misses(9900), READ, known_fields=KNOWN)
    assert time.process_time() - started < 1.0


# characterization (green before the fix): the hint limit must keep the first hints
def test_the_first_unknown_names_carry_a_did_you_mean_hint() -> None:
    warnings = validate_filter(_near_misses(30), READ, known_fields=KNOWN)
    assert warnings[0] == (
        "field 'customer_field_000_0' is not in the known schema of this "
        "collection; did you mean 'customer_field_000'?"
    )
    assert all("did you mean" in warning for warning in warnings[:HINTED])


def test_unknown_names_past_the_hint_limit_are_still_reported_without_hint() -> (
    None
):
    warnings = validate_filter(_near_misses(30), READ, known_fields=KNOWN)
    assert warnings[HINTED] == (
        "field 'customer_field_020_20' is not in the known schema of this "
        "collection"
    )


# characterization (green before the fix): the set based dedupe must keep reporting once
def test_a_repeated_unknown_name_is_reported_once() -> None:
    warnings = validate_filter(
        {"$and": [{"custmer": 1}, {"custmer": 2}]},
        READ,
        known_fields=["customer"],
    )
    assert warnings == (
        "field 'custmer' is not in the known schema of this collection; "
        "did you mean 'customer'?",
    )


def test_the_warnings_stop_at_one_hundred_and_one_line_counts_the_rest() -> (
    None
):
    warnings = validate_filter(_near_misses(9900), READ, known_fields=KNOWN)
    assert len(warnings) == 101
    assert warnings[0].startswith("field 'customer_field_000_0' ")
    assert warnings[99].startswith("field 'customer_field_099_99' ")
    assert warnings[100] == "... and 9800 more unknown fields"


def test_exactly_one_hundred_unknown_names_get_no_closing_line() -> None:
    warnings = validate_filter(_near_misses(100), READ, known_fields=KNOWN)
    assert len(warnings) == 100
    assert all(warning.startswith("field '") for warning in warnings)


def test_one_more_than_the_cap_is_counted_in_the_closing_line() -> None:
    warnings = validate_filter(_near_misses(101), READ, known_fields=KNOWN)
    assert len(warnings) == 101
    assert warnings[100] == "... and 1 more unknown fields"
