"""The parameters `field`, `sort`, `window` and `partition_by` of `beanie.agg`
have types, not `Any`."""

import inspect
import typing

import pytest

from beanie import agg

pytestmark = pytest.mark.unit

NAMES = {"field", "sort", "window", "partition_by", "x", "y"}


def _signatures():
    for name in agg.__all__:
        value = getattr(agg, name)
        if not inspect.isclass(value):
            continue
        for member_name in ("__init__", "over"):
            member = value.__dict__.get(member_name)
            if member is not None:
                yield f"{name}.{member_name}", member
    yield "sort_spec", agg.sort_spec


def any_parameters(signatures) -> list[str]:
    found = []
    for label, function in signatures:
        hints = typing.get_type_hints(function)
        for parameter in inspect.signature(function).parameters:
            if parameter in NAMES and hints.get(parameter) is typing.Any:
                found.append(f"{label}({parameter})")
    return found


def test_no_field_sort_or_window_parameter_is_any():
    assert any_parameters(_signatures()) == []


def test_a_checked_parameter_that_is_any_is_found():
    def bad(field: typing.Any, sort: str): ...

    assert any_parameters([("bad", bad)]) == ["bad(field)"]
