"""The `role create` examples of the notebook pages run (BEANI-2328, F13).

`--connection-string` is an option of the group (`beanie mcp`, `beanie admin`),
not of `role create`: written after `role create` the command stops with
"No such option". The examples must have it before `role`.
"""

import re
import shlex

import pytest
from click.testing import CliRunner

from beanie.executors.cli import cli
from tests.support.database import server_dsn
from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs" / "batteries"
COMMAND = re.compile(
    r"^(beanie (?:mcp|admin) .*role create .*)$", re.MULTILINE
)


def _examples() -> list[tuple[str, str]]:
    found = []
    for page in sorted(DOCS.glob("*.md")):
        for match in COMMAND.finditer(page.read_text(encoding="utf-8")):
            found.append((page.name, match.group(1)))
    return found


def test_the_pages_have_role_create_examples():
    names = {page for page, _ in _examples()}
    assert {"admin-notebook.md", "admin-notebook-security.md"} <= names


@pytest.mark.parametrize("page,command", _examples())
def test_the_options_of_the_example_are_accepted(page, command):
    words = shlex.split(command.replace("$MONGODB_URI", server_dsn()))
    assert words[0] == "beanie"
    # --help is last: an option that the command does not know stops the
    # parser before the help is shown
    result = CliRunner().invoke(cli, [*words[1:], "--help"])
    assert "No such option" not in result.output, result.output
    assert result.exit_code == 0, result.output
