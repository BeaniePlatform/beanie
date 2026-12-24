"""Contract tests for user, role, and token verbs in `beanie admin` and `beanie mcp`.

Both products share one set of account commands using `create` and `delete`
(and `revoke` for tokens). The same verbs appear in help, messages, hints,
and documentation; `add` and `remove` are not commands.
"""

import re
import shlex
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from tests.support.database import server_dsn
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

PRODUCT_NAMES = ("admin", "mcp")
TABLE: dict[str, set[str]] = {
    "user": {"create", "list", "role", "password", "delete"},
    "role": {"create", "list", "delete"},
    "token": {"create", "list", "revoke"},
}
DOC_TEXTS = [
    *sorted((REPOSITORY / "docs").rglob("*.md")),
    REPOSITORY / "README.md",
    *sorted((REPOSITORY / "examples").rglob("*.md")),
]
ACCOUNT_DOCUMENTS = [
    REPOSITORY / "docs" / "batteries" / "mcp.md",
    REPOSITORY / "docs" / "batteries" / "mcp-tools.md",
    REPOSITORY / "docs" / "batteries" / "mcp-server.md",
    REPOSITORY / "docs" / "batteries" / "admin-server.md",
    REPOSITORY / "docs" / "batteries" / "admin-config.md",
    REPOSITORY / "docs" / "project" / "changelog.md",
]
OLD_WORDS = (
    r"\bremov\w+\b[^.\n]{0,40}\b(token|user|role|administrator)s?\b",
    r"\b(token|user|role)s? (is |are |was |were )?removed\b",
    r"\bmakes? (your own |a |the |new )?(role|user|token)\b",
)
DOC_COMMAND = re.compile(
    r"(?:beanie (?:admin|mcp)|\badmin --connection-string[-a-z]*)[^\n]*?"
    r"\b(user|role|token)\s+([a-z]+)\b"
)


def _product_group(product: str) -> click.Group:
    command = cli.get_command(click.Context(cli), product)
    assert isinstance(command, click.Group), product
    return command


def _code_of(
    files: Iterable[Path] = DOC_TEXTS,
) -> Iterator[tuple[str, int, str]]:
    """Yield `(relative_path, line_number, text)` for fenced blocks and inline code."""
    for path in files:
        fenced = False
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), 1
        ):
            name = path.relative_to(REPOSITORY).as_posix()
            if line.lstrip().startswith("```"):
                fenced = not fenced
            elif fenced:
                yield name, number, line
            else:
                for span in re.findall(r"`([^`]+)`", line):
                    yield name, number, span


def _lines_of(files: Iterable[Path]) -> Iterator[tuple[str, int, str]]:
    for path in files:
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), 1
        ):
            yield path.relative_to(REPOSITORY).as_posix(), number, line


def _tree(
    group: click.Command, path: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], click.Command]]:
    yield path, group
    if isinstance(group, click.Group):
        for name, command in group.commands.items():
            yield from _tree(command, (*path, name))


def _run_product(
    sync_database: Database[Any], product: str, *args: str
) -> Any:
    return CliRunner().invoke(
        cli,
        [
            product,
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            *args,
        ],
        prog_name="beanie",
    )


@pytest.mark.parametrize("product", PRODUCT_NAMES)
@pytest.mark.parametrize("kind", TABLE)
def test_the_table_of_commands(product: str, kind: str) -> None:
    group = _product_group(product).commands[kind]
    assert isinstance(group, click.Group)
    assert set(group.commands) == TABLE[kind]
    assert not [name for name, cmd in group.commands.items() if cmd.hidden]


@pytest.mark.parametrize("kind", TABLE)
def test_admin_and_mcp_have_the_same_commands(kind: str) -> None:
    assert (
        _product_group("admin").commands[kind]
        is _product_group("mcp").commands[kind]
    )


@pytest.mark.parametrize("kind", TABLE)
def test_the_help_of_a_create_and_an_end_command_uses_the_same_verb(
    kind: str,
) -> None:
    group = _product_group("admin").commands[kind]
    assert isinstance(group, click.Group)
    end = "revoke" if kind == "token" else "delete"
    assert (group.commands["create"].help or "").startswith("Create")
    assert (group.commands[end].help or "").startswith(end.capitalize())
    for command in group.commands.values():
        assert not re.search(
            r"\b(remove|removes|make|makes)\b", command.help or "", re.I
        )


@pytest.mark.parametrize("product", PRODUCT_NAMES)
@pytest.mark.parametrize("kind", TABLE)
@pytest.mark.parametrize("old", ["add", "remove"])
def test_the_old_words_are_not_commands(
    product: str, kind: str, old: str
) -> None:
    result = CliRunner().invoke(cli, [product, kind, old, "x"])
    assert result.exit_code == 2
    assert "No such command" in result.output
    assert "renamed" not in result.output


def test_no_command_of_the_two_products_is_called_add_or_remove() -> None:
    for product in PRODUCT_NAMES:
        names = {
            path[-1] for path, _ in _tree(_product_group(product)) if path
        }
        assert not names & {"add", "remove"}, product


def test_the_documents_never_use_add_or_remove_for_these_commands() -> None:
    found = [
        f"{name}:{number}: {code[:80]}"
        for name, number, code in _code_of()
        if re.search(r"\b(user|role|token)s? (add|remove)\b", code)
        or re.search(r"create\|list\|remove", code)
    ]
    assert found == []


def test_every_command_of_the_documents_exists() -> None:
    seen = 0
    for name, number, line in _code_of(DOC_TEXTS):
        for match in DOC_COMMAND.finditer(line):
            kind, verb = match.groups()
            seen += 1
            assert verb in TABLE[kind], f"{name}:{number}: {kind} {verb}"
    assert seen >= 5


def test_the_account_documents_say_create_and_delete_in_their_prose() -> None:
    found = [
        f"{name}:{number}: {match.group(0)}"
        for name, number, line in _lines_of(ACCOUNT_DOCUMENTS)
        for pattern in OLD_WORDS
        for match in re.finditer(pattern, line, re.I)
    ]
    assert found == []


@pytest.mark.parametrize("product", PRODUCT_NAMES)
def test_the_messages_say_created_and_deleted(
    sync_database: Database[Any], product: str
) -> None:
    role = _run_product(
        sync_database,
        product,
        "role",
        "create",
        "support",
        "--mode",
        "read-only",
        "--collections",
        "selected",
        "--select-name",
        "orders",
    )
    assert role.exit_code == 0, role.output
    made = _run_product(
        sync_database, product, "user", "create", "ann", "--role", "support"
    )
    assert made.exit_code == 0, made.output
    assert "Created user ann" in made.output
    assert f"`beanie {product} token create ann --name CLIENT`" in made.output
    token = _run_product(
        sync_database, product, "token", "create", "ann", "--name", "t"
    )
    assert token.exit_code == 0, token.output
    revoked = _run_product(
        sync_database, product, "token", "revoke", "ann", "t"
    )
    assert revoked.exit_code == 0, revoked.output
    assert "Revoked the token t of ann." in revoked.output
    deleted_user = _run_product(
        sync_database, product, "user", "delete", "ann"
    )
    assert deleted_user.exit_code == 0, deleted_user.output
    assert "Deleted ann and their tokens." in deleted_user.output
    deleted_role = _run_product(
        sync_database, product, "role", "delete", "support"
    )
    assert deleted_role.exit_code == 0, deleted_role.output
    assert "Deleted role support." in deleted_role.output


@pytest.mark.parametrize("product", PRODUCT_NAMES)
def test_an_empty_list_says_how_to_create_one(
    sync_database: Database[Any], product: str
) -> None:
    listed = _run_product(sync_database, product, "user", "list")
    assert listed.exit_code == 0, listed.output
    assert (
        f"Create a role first, then a user with `beanie {product} user create NAME --role ROLE`"
        in listed.output
    )


def test_the_example_of_the_users_in_the_document_runs_on_a_database(
    sync_database: Database[Any],
) -> None:
    commands = [
        shlex.split(line, comments=True)[2:]
        for _, _, line in _code_of(
            [REPOSITORY / "docs" / "batteries" / "mcp-server.md"]
        )
        if re.match(r"beanie mcp user (create|role|list|delete)\b", line)
    ]
    assert [cmd[1] for cmd in commands] == ["create", "role", "list", "delete"]
    made = _run_product(
        sync_database,
        "mcp",
        "role",
        "create",
        "support",
        "--mode",
        "read-only",
        "--collections",
        "selected",
        "--select-name",
        "orders",
    )
    assert made.exit_code == 0, made.output
    for preset_name in ("viewer", "editor"):
        created = _run_product(
            sync_database,
            "mcp",
            "role",
            "create",
            preset_name,
            "--preset",
            preset_name,
        )
        assert created.exit_code == 0, created.output
    for words in commands:
        result = _run_product(sync_database, "mcp", *words)
        assert result.exit_code == 0, (words, result.output)
