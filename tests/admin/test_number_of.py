"""Unit tests for `beanie._numbers.number_of` and its finite-number callers."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from bson import Decimal128

from beanie._numbers import number_of
from beanie.agg import Rows
from beanie.exceptions import ContainerError, QueryError
from beanie.notebook._container.http import _limits
from beanie.notebook._container.limits import Limits, capped

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "value, expected",
    [
        (3, 3.0),
        (-2, -2.0),
        (0, 0.0),
        (2.5, 2.5),
        (Decimal("1.5"), 1.5),
        (Decimal128("2.50"), 2.5),
        (10**300, 1e300),
    ],
)
def test_a_finite_number_is_a_float(value: Any, expected: float) -> None:
    got = number_of(value)
    assert got == expected
    assert isinstance(got, float)


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        None,
        "3",
        b"3",
        [3],
        float("nan"),
        float("inf"),
        float("-inf"),
        Decimal("NaN"),
        Decimal("sNaN"),
        Decimal("Infinity"),
        Decimal("1e999"),
        Decimal128("NaN"),
        Decimal128("Infinity"),
        10**400,
        -(10**400),
    ],
)
def test_what_is_no_finite_number_is_none(value: Any) -> None:
    assert number_of(value) is None


NOT_FINITE: list[Any] = [
    float("nan"),
    float("inf"),
    -float("inf"),
    True,
    10**400,
]


@pytest.mark.parametrize("value", NOT_FINITE)
def test_a_limit_that_is_no_finite_number_is_refused(value: Any) -> None:
    with pytest.raises(ContainerError, match="memory_mb"):
        capped(Limits(memory_mb=value), Limits(), Limits())


@pytest.mark.parametrize("value", [1, 512])
def test_a_finite_integer_limit_passes_and_keeps_its_value(value: int) -> None:
    got = capped(Limits(memory_mb=value), Limits(), Limits(memory_mb=10**6))
    assert got.memory_mb == value


@pytest.mark.parametrize("value", [0.5, 1.5])
def test_a_finite_float_limit_passes_and_keeps_its_value(value: float) -> None:
    got = capped(Limits(cpus=value), Limits(), Limits(cpus=10.0))
    assert got.cpus == value


@pytest.mark.parametrize("fractional", [0.5, 1.5])
def test_a_fractional_integer_limit_is_refused(fractional: Any) -> None:
    with pytest.raises(ContainerError, match="whole number") as raised:
        capped(Limits(memory_mb=fractional), Limits(), Limits(memory_mb=10**6))
    assert "memory_mb" in str(raised.value)
    assert raised.value.beanie_hint


@pytest.mark.parametrize("field", ["memory_mb", "cpus"])
@pytest.mark.parametrize("value", NOT_FINITE)
def test_a_limit_in_a_request_that_is_no_finite_number_is_refused(
    field: str,
    value: Any,
) -> None:
    with pytest.raises(ContainerError, match=field) as raised:
        _limits({field: value, "pids": 5})
    assert raised.value.beanie_code == "request"
    assert raised.value.beanie_hint


def test_a_finite_limit_in_a_request_is_kept() -> None:
    assert _limits({"memory_mb": 256, "cpus": 1.5}) == Limits(
        memory_mb=256, cpus=1.5
    )


@pytest.mark.parametrize("value", [float("nan"), float("inf"), True, 10**400])
def test_a_window_bound_that_is_no_finite_number_is_refused(
    value: Any,
) -> None:
    with pytest.raises(QueryError, match="bounds are numbers"):
        Rows(value, 0)


def test_a_finite_window_bound_is_kept() -> None:
    assert Rows(-2, 0).compile() == {"documents": [-2, 0]}
