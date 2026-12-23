"""Contract tests for embedding worker option validation (_check_options)."""

import math
from typing import Any

import pytest

from beanie import Document, embedding_worker
from beanie.embedding_worker import MAX_LEASE_SECONDS, run_embedding_worker
from beanie.exceptions import UsageError

pytestmark = pytest.mark.contract


class WorkerArticle(Document):
    description: str | None = None


GOOD: dict[str, Any] = {
    "batch_size": 32,
    "max_wait": 2.0,
    "retries": 3,
    "lease_seconds": 30.0,
}

BAD: list[tuple[str, Any]] = [
    ("batch_size", 0),
    ("batch_size", -1),
    ("batch_size", 1.5),
    ("batch_size", True),
    ("batch_size", "3"),
    ("batch_size", None),
    ("max_wait", -0.1),
    ("max_wait", math.nan),
    ("max_wait", math.inf),
    ("max_wait", "2"),
    ("max_wait", True),
    ("max_wait", 10**400),
    ("retries", -1),
    ("retries", 1.5),
    ("retries", True),
    ("retries", None),
    ("lease_seconds", 0),
    ("lease_seconds", 0.5),
    ("lease_seconds", -1),
    ("lease_seconds", math.nan),
    ("lease_seconds", math.inf),
    ("lease_seconds", "30"),
    ("lease_seconds", True),
    ("lease_seconds", 10**400),
    ("lease_seconds", -(10**400)),
]


@pytest.mark.parametrize("name, value", BAD, ids=repr)
async def test_invalid_option_is_refused_before_worker_starts(
    name: str, value: Any
) -> None:
    with pytest.raises(UsageError) as caught:
        await run_embedding_worker(WorkerArticle, **{name: value})
    assert name in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "options",
    [
        {"batch_size": 1},
        {"max_wait": 0},
        {"max_wait": 0.0},
        {"retries": 0},
        {"lease_seconds": 1},
        {"lease_seconds": 30.0},
    ],
)
def test_boundary_valid_options_pass_check(options: dict[str, Any]) -> None:
    embedding_worker._check_options(**{**GOOD, **options})


@pytest.mark.parametrize("value", [1e300, 10**20, 1e10, 3.2e8])
def test_lease_exceeding_maximum_is_refused_with_limit(value: float) -> None:
    with pytest.raises(UsageError) as caught:
        embedding_worker._check_options(**{**GOOD, "lease_seconds": value})
    assert "lease_seconds" in str(caught.value)
    assert "at most" in str(caught.value)
    assert "at most" in caught.value.beanie_hint


def test_maximum_accepted_lease_fits_64bit_milliseconds() -> None:
    embedding_worker._check_options(
        **{**GOOD, "lease_seconds": MAX_LEASE_SECONDS}
    )
    assert int(MAX_LEASE_SECONDS * 1000) < 2**63
