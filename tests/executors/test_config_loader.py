"""Unit tests for config type checking (`fits`) and `read_config` default-map
scoping in `beanie.executors._config`."""

from __future__ import annotations

from pathlib import Path

import click
import pytest

from beanie.executors._config import (
    ConfigSpec,
    config_value,
    fits,
    read_config,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "value, expected",
    [
        (0, True),
        (42, True),
        (-1, True),
        (91.5, False),
        (0.5, False),
        (1.0, False),
        (True, False),
        (False, False),
        ("42", False),
    ],
)
def test_fits_int_accepts_only_plain_integers(
    value: object, expected: bool
) -> None:
    assert fits(value, int) is expected


@pytest.mark.parametrize(
    "value, expected",
    [
        (1.5, True),
        (0.0, True),
        (1, True),
        (True, False),
        (False, False),
        ("1.5", False),
    ],
)
def test_fits_float_accepts_numbers_but_not_booleans(
    value: object, expected: bool
) -> None:
    assert fits(value, float) is expected


def test_read_config_puts_only_command_params_in_default_map(
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.toml"
    path.write_text("max_limit = 50\nhistory = true\n", encoding="utf-8")

    @click.group()
    @click.option("--max-limit", type=int, default=25)
    def root(max_limit: int) -> None:
        del max_limit

    spec = ConfigSpec(
        keys={
            "max_limit": ("max_limit", int),
            "history": ("history", bool),
        }
    )
    ctx = click.Context(root)
    read_config(ctx, str(path), spec)

    assert ctx.default_map == {"max_limit": 50}
    assert "history" not in ctx.default_map
    assert config_value(ctx, "max_limit") == 50
    assert config_value(ctx, "history") is True
