"""Contract tests for the `beanie notebook image` CLI command tree, CLI surface
snapshot, and documentation alignment."""

import json
import re
from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner, Result

from beanie.executors.cli import cli
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

DOCS = REPOSITORY / "docs"
SURFACE = REPOSITORY / "tests" / "ci" / "cli_surface.json"


def run_cli(*args: str) -> Result:
    return CliRunner().invoke(cli, list(args))


# -- Command tree contract -----------------------------------------------------


def test_the_old_notebook_image_group_is_absent_from_root_commands() -> None:
    commands = cli.list_commands(click.Context(cli))
    assert "notebook-image" not in commands
    assert "notebook" in commands
    assert "notebook-runner" in commands


def test_the_old_notebook_image_group_is_an_unknown_command() -> None:
    result = run_cli("notebook-image", "describe", "some.module")
    assert result.exit_code == 2
    assert "No such command 'notebook-image'" in result.output


def test_root_help_omits_old_group_and_names_notebook_tools() -> None:
    result = run_cli("--help")
    assert result.exit_code == 0, result.output
    assert "notebook-image" not in result.output
    assert "notebook-runner" in result.output
    notebook_line = next(
        line
        for line in result.output.splitlines()
        if re.match(r"^\s+notebook\s+", line)
    )
    assert "image" in notebook_line
    assert "login-plan" in notebook_line


def test_notebook_group_exposes_login_plan_and_image_subgroups() -> None:
    result = run_cli("notebook", "--help")
    assert result.exit_code == 0, result.output
    assert "login-plan" in result.output
    assert re.search(r"^\s+image\b", result.output, re.MULTILINE)


def test_notebook_image_group_exposes_describe_and_check() -> None:
    result = run_cli("notebook", "image", "--help")
    assert result.exit_code == 0, result.output
    assert re.search(r"^\s+describe\b", result.output, re.MULTILINE)
    assert re.search(r"^\s+check\b", result.output, re.MULTILINE)


def test_notebook_image_group_is_visible_without_working_name_note() -> None:
    root_ctx = click.Context(cli)
    notebook = cli.get_command(root_ctx, "notebook")
    assert isinstance(notebook, click.Group)
    image = notebook.get_command(click.Context(notebook), "image")
    assert image is not None
    assert image.hidden is False
    assert "working name" not in (image.help or "").lower()


def test_describe_requires_at_least_one_module() -> None:
    result = run_cli("notebook", "image", "describe")
    assert result.exit_code == 2
    assert "MODULES" in result.output


def test_check_requires_expect_option() -> None:
    result = run_cli(
        "notebook", "image", "check", "registry.example/img@sha256:0"
    )
    assert result.exit_code == 2
    assert "--expect" in result.output


def test_check_refuses_non_description_expect_file(tmp_path: Path) -> None:
    bad = tmp_path / "expected.json"
    bad.write_text("not json", encoding="utf-8")
    result = run_cli(
        "notebook",
        "image",
        "check",
        "registry.example/img@sha256:0",
        "--expect",
        str(bad),
    )
    assert result.exit_code == 2
    assert "not a description" in result.stderr


def test_check_help_lists_expected_options() -> None:
    result = run_cli("notebook", "image", "check", "--help")
    assert result.exit_code == 0, result.output
    for option in ("--expect", "--modules", "--engine-socket", "--timeout"):
        assert option in result.output
    assert "120" in result.output


def test_check_timeout_option_defaults_to_120_positive_int() -> None:
    root_ctx = click.Context(cli)
    notebook = cli.get_command(root_ctx, "notebook")
    assert isinstance(notebook, click.Group)
    image = notebook.get_command(click.Context(notebook), "image")
    assert isinstance(image, click.Group)
    check = image.get_command(click.Context(image), "check")
    assert check is not None
    timeout = next(
        (p for p in check.params if "--timeout" in p.opts),
        None,
    )
    assert isinstance(timeout, click.Option)
    assert timeout.default == 120
    assert isinstance(timeout.type, click.IntRange)
    assert timeout.type.min == 1


# -- CLI surface snapshot ------------------------------------------------------


def _snapshot() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(SURFACE.read_text(encoding="utf-8"))
    return data


def test_cli_surface_snapshot_omits_old_group() -> None:
    assert [
        key for key in _snapshot() if key.startswith("beanie notebook-image")
    ] == []


def test_cli_surface_snapshot_lists_visible_notebook_image_commands() -> None:
    snapshot = _snapshot()
    for path in (
        "beanie notebook image",
        "beanie notebook image describe",
        "beanie notebook image check",
    ):
        assert path in snapshot, path
        assert snapshot[path]["hidden"] is False, path


def test_cli_surface_snapshot_preserves_check_and_describe_parameters() -> (
    None
):
    snapshot = _snapshot()
    names = {
        tuple(param["names"])
        for param in snapshot["beanie notebook image check"]["parameters"]
    }
    assert names == {
        ("image",),
        ("--engine-socket",),
        ("--expect",),
        ("--modules",),
        ("--timeout",),
    }
    describe = snapshot["beanie notebook image describe"]["parameters"]
    assert [param["names"] for param in describe] == [["modules"]]


# -- Documentation alignment ---------------------------------------------------


def test_no_docs_page_except_changelog_mentions_old_group() -> None:
    offenders = [
        str(page.relative_to(DOCS))
        for page in sorted(DOCS.rglob("*.md"))
        if page.name != "changelog.md"
        and "beanie notebook-image" in page.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_commands_docs_list_notebook_image_commands_and_exit_codes() -> None:
    text = (DOCS / "project" / "commands.md").read_text(encoding="utf-8")
    assert "`beanie notebook image check`" in text
    assert "`beanie notebook image describe`" in text
    assert "working name" not in text.lower()
    collapsed = " ".join(text.split())
    assert "`beanie notebook image` has its own codes" in collapsed


def test_notebook_image_docs_name_describe_check_and_expect() -> None:
    text = (DOCS / "batteries" / "admin-notebook-image.md").read_text(
        encoding="utf-8"
    )
    assert "beanie notebook image describe" in text
    assert "beanie notebook image check" in text
    assert "--expect" in text


def test_changelog_records_notebook_image_group_move() -> None:
    text = (DOCS / "project" / "changelog.md").read_text(encoding="utf-8")
    assert "beanie notebook image" in text
