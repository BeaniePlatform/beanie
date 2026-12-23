"""Unit tests (SEC-AUDIT S3-010): the cut of a list for the audit and the
journal keeps what fits, says nothing at the cap and says how many it left out
one above it."""

from __future__ import annotations

import pytest

from beanie.platform.access._shape import (
    _MAX_ITEMS,
    _MAX_KEYS,
    _field_names,
    _value_free,
)

pytestmark = pytest.mark.unit


def _documents(count: int) -> list[dict[str, int]]:
    return [{f"field_{number:05d}": 1 for number in range(count)}]


def test_field_names_at_the_cap_have_no_marker() -> None:
    names = _field_names(_documents(_MAX_KEYS))
    assert len(names) == _MAX_KEYS
    assert not any("more" in name for name in names)


def test_field_names_one_over_the_cap_say_how_many_were_left_out() -> None:
    names = _field_names(_documents(_MAX_KEYS + 1))
    assert len(names) == _MAX_KEYS + 1
    assert names[-1] == "... 1 more items"
    assert names[:-1] == sorted(names[:-1])


def test_a_list_of_a_pipeline_at_the_cap_has_no_marker() -> None:
    cut = _value_free([1] * _MAX_ITEMS)
    assert len(cut) == _MAX_ITEMS
    assert all("more" not in str(item) for item in cut)


def test_a_list_of_a_pipeline_one_over_the_cap_has_the_marker() -> None:
    cut = _value_free([1] * (_MAX_ITEMS + 1))
    assert len(cut) == _MAX_ITEMS + 1
    assert cut[-1] == "... 1 more items"
