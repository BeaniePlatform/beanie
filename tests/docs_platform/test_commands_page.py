"""docs/project/commands.md, the page of the `beanie` command: it names every
command of the real command tree, its links lead to a page and a heading that
exist, and its exit codes are the codes the commands return."""

import re
import textwrap
from pathlib import Path

import click
import pytest
from click.testing import CliRunner
from pymongo import MongoClient

from beanie.executors.cli import _OLD, _PARTS, cli
from tests.support.database import server_dsn, unique_database_name
from tests.support.process import REPOSITORY
from tests.support.process_state import forgotten_modules

DOCS = REPOSITORY / "docs"
PAGE = DOCS / "project" / "commands.md"
# the verbs under `beanie admin` and `beanie mcp` share one row of the table
SHARED = {"admin", "mcp"}
SHARED_VERBS = ("user", "role", "token", "history retain")


def _leaves(command, path, context):
    """The visible commands of the tree, as lists of words."""
    if getattr(command, "hidden", False):
        return
    if isinstance(command, click.Group):
        for name in command.list_commands(context):
            inner = command.get_command(context, name)
            yield from _leaves(inner, [*path, name], click.Context(inner))
    else:
        yield path


def _tree():
    context = click.Context(cli)
    found = []
    for name in _PARTS:
        try:
            command = cli.get_command(context, name)
        except click.ClickException:
            # the extra of this part is not installed in this environment
            found.append([name])
            continue
        found.extend(_leaves(command, [name], click.Context(command)))
    return found


def _page() -> str:
    return PAGE.read_text(encoding="utf8")


def test_every_visible_command_is_on_the_page():
    text = _page()
    missing = []
    for words in _tree():
        if words[0] in SHARED and len(words) > 1:
            verb = " ".join(words[1:3]) if words[1] == "history" else words[1]
            if verb not in SHARED_VERBS:
                missing.append(" ".join(words))
            continue
        if f"`beanie {' '.join(words)}`" not in text:
            missing.append(" ".join(words))
    assert not missing, missing
    for verb in SHARED_VERBS:
        assert verb.split()[0] in text


def test_the_codes_of_the_image_tools_are_on_the_page():
    assert "`beanie notebook image` has its own codes" in _page()


def test_the_page_names_no_command_that_does_not_exist():
    names = set(_PARTS)
    named = set()
    for span in re.findall(r"`beanie ([a-z][a-z -]*)`", _page()):
        named.add(span.split()[0])
    unknown = {n for n in named if n not in names and n not in _OLD}
    assert not unknown, unknown


def test_the_old_names_are_hidden_and_the_page_says_so():
    context = click.Context(cli)
    for old in _OLD:
        assert old not in cli.list_commands(context)
    text = _page()
    assert "`beanie migrate` and `beanie new-migration`" in text


def _slug(heading: str) -> str:
    text = heading.strip().lower()
    text = re.sub(r"[`*]", "", text)
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s+", "-", text)


def _anchors(path: Path) -> set[str]:
    return {
        _slug(match.group(1))
        for match in re.finditer(
            r"^#{1,6} (.+)$", path.read_text(encoding="utf8"), re.M
        )
    }


def test_the_links_of_the_page_lead_to_a_heading_that_exists():
    bad = []
    for name, anchor in re.findall(r"\]\(([^)#\s]+\.md)(#[^)]*)?\)", _page()):
        path = (PAGE.parent / name).resolve()
        if not path.is_file():
            bad.append(name)
        elif anchor and anchor[1:] not in _anchors(path):
            bad.append(f"{name}{anchor}")
    assert not bad, bad


def test_the_pages_that_point_here_exist():
    for name in ("batteries/cli.md", "batteries/index.md"):
        text = (DOCS / name).read_text(encoding="utf8")
        assert "project/commands.md" in text, name
    cli_page = (DOCS / "batteries" / "cli.md").read_text(encoding="utf8")
    assert "your own" in cli_page.split("\n\n", 2)[1]


# ------------------------------------------------------------ exit codes


def _run(*args):
    return CliRunner().invoke(cli, list(args))


def test_code_2_is_the_command_line_that_click_rejects(tmp_path):
    assert _run("nosuch").exit_code == 2
    assert _run("auth", "keys", "new", "--alg", "HS256").exit_code == 2
    assert _run("sensitive").exit_code == 2  # a missing --models
    assert _run("inspect", "--sample", "0").exit_code == 2


def test_code_1_is_a_refusal_with_one_error_line(tmp_path, monkeypatch):
    for name in ("BEANIE_URI", "BEANIE_DB"):
        monkeypatch.delenv(name, raising=False)
    result = _run("inspect")
    assert result.exit_code == 1
    assert result.output.startswith("Error: no connection string")
    result = _run("sensitive", "--models", "no_such_module_for_the_page")
    assert result.exit_code == 1
    assert "Error: could not import" in result.output
    key = tmp_path / "k.pem"
    assert _run("auth", "keys", "new", "--out", str(key)).exit_code == 0
    again = _run("auth", "keys", "new", "--out", str(key))
    assert again.exit_code == 1
    assert "Error:" in again.output
    assert "--force" in again.output
    assert (
        _run("auth", "keys", "new", "--out", str(key), "--force").exit_code
        == 0
    )


@pytest.fixture
def models(tmp_path):
    package = tmp_path / "docs_cli_shop"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "models.py").write_text(
        textwrap.dedent(
            """
            from beanie import Document

            class Gadget(Document):
                name: str
                price: float

                class Settings:
                    name = "docs_cli_gadgets"
                    use_revision = True
            """
        )
    )
    with forgotten_modules("docs_cli_shop"):
        yield "docs_cli_shop.models"


def test_a_server_start_that_is_refused_is_code_1(models, tmp_path):
    result = _run(
        "--root",
        str(tmp_path),
        "mcp",
        "--models",
        models,
        "--connection-string",
        server_dsn(),
        "--database",
        unique_database_name("cli"),
        "--run",
        "server",
    )
    assert result.exit_code == 1
    assert "--transport http" in result.output


@pytest.fixture
def database_name():
    return unique_database_name("cli")


@pytest.fixture
def database(database_name):
    client = MongoClient(server_dsn())
    name = database_name
    client.drop_database(name)
    yield client[name]
    client.drop_database(name)
    client.close()


def _connect(name):
    return [
        "--connection-string",
        server_dsn(),
        "--database",
        name,
    ]


def test_diff_fails_with_code_1_on_findings_and_never_does_not(
    models, database, database_name, tmp_path
):
    database.docs_cli_gadgets.insert_many(
        [{"name": "a", "price": 1.5}, {"name": "b", "price": "x"}]
    )
    found = _run(
        "--root",
        str(tmp_path),
        "diff",
        *_connect(database_name),
        "--models",
        models,
    )
    assert found.exit_code == 1
    assert "[type_mismatch]" in found.output
    never = _run(
        "--root",
        str(tmp_path),
        "diff",
        *_connect(database_name),
        "--models",
        models,
        "--fail-on",
        "never",
    )
    assert never.exit_code == 0
    assert never.output == found.output


def test_compat_check_is_1_when_a_collection_waits_and_0_when_not(
    models, database, database_name, tmp_path
):
    clean = _run(
        "--root",
        str(tmp_path),
        "compat",
        "check",
        *_connect(database_name),
        "--models",
        models,
    )
    assert clean.exit_code == 0
    assert "compatible: true" in clean.output
    database.docs_cli_gadgets.insert_one(
        {"name": "a", "price": 1.0, "revision_id": "7"}
    )
    waiting = _run(
        "--root",
        str(tmp_path),
        "compat",
        "check",
        *_connect(database_name),
        "--models",
        models,
    )
    assert waiting.exit_code == 1
    assert "compatible: false" in waiting.output


def test_the_commands_named_as_loading_models_do_take_models():
    """docs/batteries/admin.md names the commands that import your module;
    each of them has an option or an argument for it (`inspect` has none)."""
    text = (DOCS / "batteries" / "admin.md").read_text(encoding="utf8")
    sentence = re.search(
        r"The commands that load models \(([^)]*)\)", text
    ).group(1)
    named = re.findall(r"`beanie ([a-z-]+)`", sentence)
    assert named
    assert "inspect" not in named
    assert "generate" not in named
    context = click.Context(cli)
    for name in named:
        command = cli.get_command(context, name)
        commands = [command]
        if isinstance(command, click.Group):
            commands += [
                command.get_command(context, n)
                for n in command.list_commands(context)
            ]
        takes = any(
            "--models" in getattr(param, "opts", ()) or param.name == "model"
            for each in commands
            for param in each.params
        )
        assert takes, name


def test_a_missing_migration_folder_is_code_1_for_run_and_new(tmp_path):
    gone = str(tmp_path / "nothing_here")
    new = _run("migrations", "new", "-n", "x", "--out", gone)
    run = _run(
        "migrations",
        "run",
        "--connection-string",
        server_dsn(),
        "--database",
        unique_database_name("cli"),
        "--out",
        gone,
    )
    assert (new.exit_code, run.exit_code) == (1, 1)
    assert "migrations run` and `migrations new` alike" in _page()
    bad_name = _run(
        "migrations", "new", "-n", "bad name", "--out", str(tmp_path)
    )
    assert bad_name.exit_code == 2
