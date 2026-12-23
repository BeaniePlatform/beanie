"""Unit tests for deprecated 2.x migration controller import paths (M17)."""

import pytest

from tests.support.process import (
    REPOSITORY,
    environment_without_coverage,
    run_python_json,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "old_module, symbol",
    [
        ("beanie.migrations.controllers.iterative", "iterative_migration"),
        ("beanie.migrations.controllers.free_fall", "free_fall_migration"),
    ],
)
def test_deprecated_controller_import_warns_and_resolves_same_object(
    old_module: str, symbol: str
) -> None:
    script = f"""
import importlib
import json
import warnings

import beanie.migrations as canonical

with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    legacy = importlib.import_module({old_module!r})

same_object = getattr(legacy, {symbol!r}) is getattr(canonical, {symbol!r})
messages = [
    str(item.message)
    for item in caught
    if issubclass(item.category, DeprecationWarning)
]
print(json.dumps({{"same_object": same_object, "messages": messages}}))
"""
    result = run_python_json(
        script,
        cwd=REPOSITORY,
        env=environment_without_coverage(),
        isolated=False,
    )
    assert isinstance(result, dict)
    assert result["same_object"] is True
    assert any(old_module in message for message in result["messages"])
