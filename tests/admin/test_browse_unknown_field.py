"""Feature tests for a chip on a field the schema does not know: what it finds in the database."""

from __future__ import annotations

from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.platform.admin._browse import build_filter, parse_condition

pytestmark = pytest.mark.feature


@pytest.fixture
async def mixed(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await scratch_db["things"].insert_many(
        [
            {"label": "text-123", "zzz": "123"},
            {"label": "number-123", "zzz": 123},
            {"label": "text-nan", "zzz": "nan"},
            {"label": "number-nan", "zzz": float("nan")},
            {"label": "text-inf", "zzz": "inf"},
            {"label": "number-inf", "zzz": float("inf")},
            {"label": "text-1_000", "zzz": "1_000"},
            {"label": "number-1000", "zzz": 1000},
            {"label": "text-true", "zzz": "true"},
            {"label": "flag-true", "zzz": True},
            {"label": "text-false", "zzz": "false"},
            {"label": "flag-false", "zzz": False},
            {"label": "text-null", "zzz": "null"},
            {"label": "real-null", "zzz": None},
            {"label": "text-1e5", "zzz": "1e5"},
            {"label": "number-1e5", "zzz": 100000.0},
            {"label": "text-12.5", "zzz": "12.5"},
            {"label": "number-12.5", "zzz": 12.5},
            {"label": "text--7", "zzz": "-7"},
            {"label": "number--7", "zzz": -7},
            {"label": "text-25-digits", "zzz": "9" * 25},
        ]
    )
    return scratch_db


async def _found(db: AsyncDatabase[Any], chip: str) -> set[str]:
    flt = build_filter([parse_condition(chip)], None)
    return {row["label"] async for row in db["things"].find(flt)}


async def test_a_number_like_text_finds_both_the_text_and_the_number(
    mixed: AsyncDatabase[Any],
) -> None:
    assert await _found(mixed, "zzz|is|123") == {"text-123", "number-123"}


@pytest.mark.parametrize("word", ["nan", "inf"])
async def test_nan_and_inf_are_only_text(
    mixed: AsyncDatabase[Any], word: str
) -> None:
    assert await _found(mixed, f"zzz|is|{word}") == {f"text-{word}"}


async def test_an_underscore_number_is_only_text(
    mixed: AsyncDatabase[Any],
) -> None:
    assert await _found(mixed, "zzz|is|1_000") == {"text-1_000"}


async def test_a_plain_number_still_finds_the_number(
    mixed: AsyncDatabase[Any],
) -> None:
    assert "number-1000" in await _found(mixed, "zzz|is|1000")


async def test_true_finds_both_the_text_and_the_flag(
    mixed: AsyncDatabase[Any],
) -> None:
    assert await _found(mixed, "zzz|is|true") == {"text-true", "flag-true"}


@pytest.mark.parametrize(
    "word, labels",
    [
        ("false", {"text-false", "flag-false"}),
        ("null", {"text-null", "real-null"}),
        ("1e5", {"text-1e5", "number-1e5"}),
        ("12.5", {"text-12.5", "number-12.5"}),
        ("-7", {"text--7", "number--7"}),
        ("9" * 25, {"text-25-digits"}),
    ],
)
async def test_every_kind_of_word_finds_the_text_and_what_it_may_mean(
    mixed: AsyncDatabase[Any], word: str, labels: set[str]
) -> None:
    assert await _found(mixed, f"zzz|is|{word}") == labels


async def test_is_not_leaves_out_the_text_and_the_number(
    mixed: AsyncDatabase[Any],
) -> None:
    found = await _found(mixed, "zzz|is_not|123")
    assert not found & {"text-123", "number-123"}
    assert {"text-nan", "number-1000"} <= found


async def test_above_and_below_compare_numbers_only(
    mixed: AsyncDatabase[Any],
) -> None:
    above = await _found(mixed, "zzz|above|500")
    assert {"number-1000", "number-1e5"} <= above
    assert not above & {"text-123", "number-123", "text-1_000"}
    below = await _found(mixed, "zzz|below|13")
    assert {"number-12.5", "number--7"} <= below
    assert "number-123" not in below


async def test_contains_looks_in_text_only(mixed: AsyncDatabase[Any]) -> None:
    assert await _found(mixed, "zzz|contains|12") == {
        "text-123",
        "text-12.5",
    }
