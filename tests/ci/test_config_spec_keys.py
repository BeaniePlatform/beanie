"""Static invariant check: every key in `CONFIG_SPEC` of `beanie admin`,
`beanie mcp`, and `beanie notebook-runner` is either a Click option on that
command or read via `config_value()` in its module or `_config.py`."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import click
import pytest

from beanie.executors import (
    _admin_server,
    _config,
    _mcp_server,
    _notebook_runner,
)
from beanie.executors._config import ConfigSpec
from beanie.executors.cli import cli

pytestmark = pytest.mark.unit


def _config_value_reads(source_paths: tuple[Path, ...]) -> set[str]:
    """Option names passed as string literals to `config_value(ctx, name, ...)`."""
    reads: set[str] = set()
    for path in source_paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.id
                if isinstance(func, ast.Name)
                else (func.attr if isinstance(func, ast.Attribute) else None)
            )
            if name != "config_value" or len(node.args) < 2:
                continue
            arg = node.args[1]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                reads.add(arg.value)
    return reads


def dead_config_keys(
    spec: ConfigSpec,
    command: click.Command,
    source_paths: tuple[Path, ...],
    dynamic_reads: set[str] | None = None,
) -> list[tuple[str, str, str]]:
    """Return `(section_label, toml_key, option_name)` for every `CONFIG_SPEC`
    entry that is neither a Click parameter of `command` nor read via
    `config_value()` in `source_paths`."""
    click_params = {
        param.name for param in command.params if param.name is not None
    }
    read_keys = _config_value_reads(source_paths) | (dynamic_reads or set())
    used = click_params | read_keys

    dead: list[tuple[str, str, str]] = []
    for key, (option, _) in spec.keys.items():
        if option not in used:
            dead.append(("top", key, option))
    for section, mapping in spec.sections.items():
        for key, (option, _) in mapping.items():
            if option not in used:
                dead.append((f"[{section}]", key, option))
    return sorted(dead)


@pytest.mark.parametrize(
    "command_name, module, dynamic_reads",
    [
        (
            "admin",
            _admin_server,
            set(_admin_server.LIMIT_NAMES) | set(_config.SHARED_NAMES),
        ),
        ("mcp", _mcp_server, set(_config.SHARED_NAMES)),
        ("notebook-runner", _notebook_runner, set()),
    ],
)
def test_every_config_spec_key_is_wired_to_a_click_option_or_config_value(
    command_name: str, module: Any, dynamic_reads: set[str]
) -> None:
    command = cli.get_command(click.Context(cli), command_name)
    assert command is not None, command_name
    config_file = Path(_config.__file__)
    module_file = Path(module.__file__)
    dead = dead_config_keys(
        module.CONFIG_SPEC,
        command,
        (module_file, config_file),
        dynamic_reads=dynamic_reads,
    )
    assert dead == [], (
        f"Dead CONFIG_SPEC keys in `beanie {command_name}` (neither a Click "
        f"option nor read via config_value()): {dead}"
    )


def test_dead_config_keys_catches_unreferenced_option() -> None:
    command = click.Command("sample", params=[click.Option(["--known"])])
    spec = ConfigSpec(
        keys={
            "known": ("known", str),
            "ghost": ("ghost_option", str),
        },
        sections={"extra": {"stale": ("stale_option", int)}},
    )
    found = dead_config_keys(spec, command, ())
    assert found == [
        ("[extra]", "stale", "stale_option"),
        ("top", "ghost", "ghost_option"),
    ]
