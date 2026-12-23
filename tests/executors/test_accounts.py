"""Unit tests for account CLI role validation before opening a database connection."""

from __future__ import annotations

from typing import Any

import pytest
from click.testing import CliRunner

from beanie.executors.cli import cli

pytestmark = pytest.mark.unit


def _invoke(*args: str) -> Any:
    return CliRunner().invoke(
        cli,
        [
            *args[:1],
            "--connection-string",
            "not-a-valid-connection-string",
            *args[1:],
        ],
    )


def _assert_empty_role_rejected(result: Any) -> None:
    assert result.exit_code == 2, result.output
    assert "no database" not in result.output, result.output
    assert "Traceback" not in result.output, result.output
    assert "a role name cannot be empty" in result.output, result.output
    assert "Give a role name, for example --role support." in result.output, (
        result.output
    )
    assert "roles=[" not in result.output, result.output


@pytest.mark.parametrize("product", ["admin", "mcp"])
@pytest.mark.parametrize("bad_role", ["", "   ", "\t"])
def test_empty_or_whitespace_role_on_user_create_fails_before_connecting(
    product: str, bad_role: str
) -> None:
    _assert_empty_role_rejected(
        _invoke(product, "user", "create", "ann", "--role", bad_role)
    )


@pytest.mark.parametrize("product", ["admin", "mcp"])
@pytest.mark.parametrize(
    "extra_roles",
    [
        ("--role", "viewer", "--role", ""),
        ("--role", "", "--role", ""),
    ],
)
def test_empty_role_in_multi_role_user_create_fails_before_connecting(
    product: str, extra_roles: tuple[str, ...]
) -> None:
    _assert_empty_role_rejected(
        _invoke(product, "user", "create", "ann", *extra_roles)
    )


@pytest.mark.parametrize("product", ["admin", "mcp"])
@pytest.mark.parametrize("bad_role", ["", "   ", "\t"])
def test_single_empty_or_whitespace_role_on_user_role_fails_before_connecting(
    product: str, bad_role: str
) -> None:
    _assert_empty_role_rejected(
        _invoke(product, "user", "role", "ann", bad_role)
    )


@pytest.mark.parametrize("product", ["admin", "mcp"])
@pytest.mark.parametrize(
    "roles",
    [
        ("viewer", ""),
        ("viewer", "   "),
        ("viewer", "\t"),
        ("", ""),
    ],
)
def test_multi_arg_empty_or_whitespace_role_on_user_role_fails_before_connecting(
    product: str, roles: tuple[str, ...]
) -> None:
    _assert_empty_role_rejected(
        _invoke(product, "user", "role", "ann", *roles)
    )


@pytest.mark.parametrize("product", ["admin", "mcp"])
@pytest.mark.parametrize(
    "args",
    [
        ("user", "create", "ann", "--role", "viewer"),
        ("user", "create", "ann", "--role", "viewer", "--role", "editor"),
        ("user", "role", "ann", "viewer"),
        ("user", "role", "ann", "viewer", "editor"),
    ],
)
def test_valid_roles_pass_callback_and_reach_connection_step(
    product: str, args: tuple[str, ...]
) -> None:
    result = _invoke(product, *args)
    assert result.exit_code == 1, result.output
    assert "no database" in result.output, result.output
    assert "a role name cannot be empty" not in result.output, result.output
