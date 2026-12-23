"""Sandbox limits of `read_code`: default limits and explicit `Limits`
overrides (length, AST nodes, nesting depth, and wall-clock time)."""

from typing import Any

import pytest
from pydantic import ValidationError

from beanie.exceptions import CodeError
from beanie.platform.explore import Limits, read_code

pytestmark = pytest.mark.unit


def test_limits_defaults_match_documented_values():
    limits = Limits()
    assert limits.max_chars == 4_000
    assert limits.max_nodes == 600
    assert limits.max_depth == 24
    assert limits.max_seconds == 2.0


def test_limits_is_frozen_and_forbids_extra_fields():
    limits: Any = Limits()
    with pytest.raises(ValidationError):
        limits.max_chars = 10
    bad_kwargs: dict[str, Any] = {"unknown_limit": 1}
    with pytest.raises(ValidationError):
        Limits(**bad_kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_chars": 0},
        {"max_chars": -1},
        {"max_chars": True},
        {"max_chars": 1.5},
        {"max_chars": "10"},
        {"max_nodes": 0},
        {"max_nodes": -5},
        {"max_nodes": False},
        {"max_nodes": 1.5},
        {"max_depth": 0},
        {"max_depth": -1},
        {"max_depth": True},
        {"max_depth": 1.5},
        {"max_seconds": -0.1},
        {"max_seconds": float("nan")},
        {"max_seconds": float("inf")},
        {"max_seconds": float("-inf")},
        {"max_seconds": True},
        {"max_seconds": False},
        {"max_seconds": "1.0"},
    ],
)
def test_limits_refuses_invalid_values(kwargs):
    with pytest.raises(ValidationError):
        Limits(**kwargs)


def test_read_code_accepts_explicit_limits_none():
    parsed = read_code('frame("orders").limit(5)', limits=None)
    assert parsed.collection == "orders"
    assert parsed.pipeline == [{"$limit": 5}]


def test_read_code_refuses_non_limits_argument():
    bad_limits: Any = "fast"
    with pytest.raises(CodeError, match="Limits") as exc_info:
        read_code('frame("orders").limit(1)', limits=bad_limits)
    assert exc_info.value.beanie_hint
    assert "Limits" in exc_info.value.beanie_hint


def test_max_seconds_zero_refuses_read_with_hint():
    with pytest.raises(
        CodeError, match=r"too long to read.*0\.0 seconds"
    ) as exc_info:
        read_code(
            'frame("orders").filter({"status": "paid"}).limit(5)',
            limits=Limits(max_seconds=0.0),
        )
    assert exc_info.value.beanie_hint
    assert "simpler" in exc_info.value.beanie_hint


def test_custom_max_chars_refuses_over_limit_and_allows_at_limit():
    code = 'frame("orders").limit(5)'
    at_limit = read_code(code, limits=Limits(max_chars=len(code)))
    assert at_limit.collection == "orders"
    assert at_limit.pipeline == [{"$limit": 5}]

    with pytest.raises(
        CodeError,
        match=rf"too long \({len(code)} characters, at most {len(code) - 1}\)",
    ) as exc_info:
        read_code(code, limits=Limits(max_chars=len(code) - 1))
    assert exc_info.value.beanie_hint
    assert "shorter" in exc_info.value.beanie_hint


def test_custom_max_nodes_exact_boundary():
    # 12 AST nodes, max depth 5: depth (5) < 11 < nodes (12)
    code = (
        'frame("orders")'
        '.filter({"status": "paid", "tier": "gold", "region": "eu"})'
        ".limit(5)"
    )
    at_limit = read_code(code, limits=Limits(max_nodes=12))
    assert at_limit.pipeline == [
        {"$match": {"status": "paid", "tier": "gold", "region": "eu"}},
        {"$limit": 5},
    ]

    with pytest.raises(CodeError, match=r"too large or too deep") as exc_info:
        read_code(code, limits=Limits(max_nodes=11))
    assert exc_info.value.beanie_hint
    assert "smaller" in exc_info.value.beanie_hint


def test_custom_max_depth_exact_boundary():
    # 10 AST nodes, max depth 5: depth limit (5) < nodes (10)
    code = (
        'frame("orders")'
        '.filter({"order": {"customer": {"account": {"tier": 1}}}})'
    )
    at_limit = read_code(code, limits=Limits(max_depth=5))
    assert at_limit.pipeline == [
        {"$match": {"order": {"customer": {"account": {"tier": 1}}}}}
    ]

    with pytest.raises(CodeError, match=r"too large or too deep") as exc_info:
        read_code(code, limits=Limits(max_depth=4))
    assert exc_info.value.beanie_hint
    assert "smaller" in exc_info.value.beanie_hint


def test_huge_code_is_refused_before_it_is_read():
    with pytest.raises(CodeError, match="too long") as exc_info:
        read_code("frame('orders')" + ".limit(1)" * (Limits().max_chars // 8))
    assert exc_info.value.beanie_hint
    assert "shorter" in exc_info.value.beanie_hint


def test_deep_nesting_is_refused():
    deep = "frame('orders').filter(" + "{'plan': " * 60 + "1" + "}" * 60 + ")"
    with pytest.raises(CodeError, match=r"deep|large") as exc_info:
        read_code(deep)
    assert exc_info.value.beanie_hint
    assert "smaller" in exc_info.value.beanie_hint
