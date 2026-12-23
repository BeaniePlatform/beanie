"""BEANI-1902 (decision 86 A of Roman): the names of the `beanie` command line
are a format that a script, a service file or a CI job sees. The commands and
options are read from the click objects (they are declared by the decorators,
so there is no literal to put in an enum) and kept as a snapshot,
tests/ci/cli_surface.json: for every command its path, whether it is hidden,
and for every parameter its kind, its option names, whether it is required and
a flag, and the environment variables that it reads.

A change is on purpose: run
    BEANIE_UPDATE_SURFACE=1 python -m pytest tests/ci/test_cli_surface.py
and write a line in the changelog.
"""

import json
import os
from pathlib import Path
from typing import Any

import click
import pytest

from beanie.executors.cli import cli

SNAPSHOT = Path(__file__).with_name("cli_surface.json")


def _parameter(parameter: click.Parameter) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "kind": "argument"
        if isinstance(parameter, click.Argument)
        else "option",
        "names": sorted([*parameter.opts, *parameter.secondary_opts]),
        "required": parameter.required,
    }
    if isinstance(parameter, click.Option):
        entry["flag"] = parameter.is_flag
    envvar = parameter.envvar
    if envvar:
        entry["envvar"] = [envvar] if isinstance(envvar, str) else list(envvar)
    return entry


def _walk(command: click.Command, path: str, ctx: click.Context, out: dict):
    out[path] = {
        "hidden": bool(command.hidden),
        "parameters": sorted(
            (_parameter(p) for p in command.params if p.name != "help"),
            key=lambda item: (item["kind"], item["names"]),
        ),
    }
    if isinstance(command, click.Group):
        for name in sorted(command.list_commands(ctx)):
            child = command.get_command(ctx, name)
            if child is not None:
                _walk(
                    child,
                    f"{path} {name}",
                    click.Context(child, parent=ctx),
                    out,
                )


def _current() -> dict[str, Any]:
    out: dict[str, Any] = {}
    _walk(cli, "beanie", click.Context(cli), out)
    return out


def differences(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for path in sorted(set(old) | set(new)):
        before, after = old.get(path), new.get(path)
        if before is None:
            lines.append(f"new command: {path}")
        elif after is None:
            lines.append(f"command gone: {path}")
        elif before != after:
            lines.append(f"{path}: was {before}, now {after}")
    return lines


def test_the_command_line_is_the_snapshot():
    current = _current()
    if os.environ.get("BEANIE_UPDATE_SURFACE"):
        SNAPSHOT.write_text(
            json.dumps(current, indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        pytest.skip("cli_surface.json rewritten")
    changed = differences(json.loads(SNAPSHOT.read_text("utf-8")), current)
    assert not changed, (
        "The command line changed:\n  "
        + "\n  ".join(changed)
        + "\nIf it is on purpose, run BEANIE_UPDATE_SURFACE=1 python -m "
        "pytest tests/ci/test_cli_surface.py and write a line in the "
        "changelog."
    )


def test_the_difference_names_the_old_and_the_new_option():
    old = {"beanie x": {"hidden": False, "parameters": [{"names": ["--a"]}]}}
    new = {"beanie x": {"hidden": False, "parameters": [{"names": ["--b"]}]}}
    (line,) = differences(old, new)
    assert "--a" in line
    assert "--b" in line


def test_the_snapshot_holds_the_known_commands():
    current = _current()
    for path in (
        "beanie migrations run",
        "beanie inspect",
        "beanie admin",
        "beanie auth keys new",
        "beanie compat check",
    ):
        assert path in current, path
