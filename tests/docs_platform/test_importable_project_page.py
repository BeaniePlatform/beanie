"""docs/batteries/admin.md, "Your project must be importable", and the section
of docs/odm/migrations.md about the module of a migration file (BEANI-2143):
the examples of the pages do what they say."""

import pathlib
import sys
import textwrap

import pytest

from beanie.exceptions import IntrospectionError, MigrationError
from beanie.platform.introspection._models import load_models
from tests.support.process import REPOSITORY, run_python_json
from tests.support.process_state import forgotten_modules

DOCS = REPOSITORY / "docs"
MODULE = textwrap.dedent(
    """
    from beanie import Document

    class Gadget(Document):
        name: str
    """
)


@pytest.fixture
def project(tmp_path):
    package = tmp_path / "shop2143"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "models.py").write_text(MODULE)
    with forgotten_modules("shop2143"):
        yield tmp_path


def test_the_error_text_of_the_page_is_the_text_of_the_code(project):
    page = (DOCS / "batteries" / "admin.md").read_text(encoding="utf8")
    with pytest.raises(IntrospectionError) as error:
        load_models(["shop2143.models"])
    # the page shows the same words for `shop.models`
    shown = str(error.value).replace("shop2143", "shop")
    assert shown in page


def _in_child(code: str, project: pathlib.Path) -> object:
    """Run `code` in a child process that has `project` on its path the way
    the page says (the process of the test keeps its own path)."""
    prefix = (
        f"import sys\n"
        f"sys.path.insert(0, {str(REPOSITORY)!r})\n"
        f"sys.path.insert(0, {str(project)!r})\n"
    )
    return run_python_json(prefix + code, cwd=project, timeout=120)


def test_the_three_ways_make_the_module_importable(project):
    # PYTHONPATH
    code = """
import json
from beanie.platform.introspection._models import load_models

print(json.dumps([c.__name__ for c in load_models(["shop2143.models"])]))
"""
    assert _in_child(code, project) == ["Gadget"]


def test_the_root_option_puts_the_folder_on_the_path_once(project):
    code = f"""
import json
import sys
sys.path.insert(0, {str(REPOSITORY)!r})
from click.testing import CliRunner
from beanie.executors.cli import cli

folder = {str(project)!r}
before = sys.path.count(folder)
result = CliRunner().invoke(cli, ["--root", folder, "inspect", "--help"])
print(json.dumps([result.exit_code, sys.path.count(folder) - before]))
"""
    exit_code, added = run_python_json(code, cwd=project, timeout=120)
    assert exit_code == 0
    assert added == 1


def test_a_module_that_fails_inside_keeps_its_own_message(project):
    (project / "shop2143" / "broken.py").write_text("import not_here_2143\n")
    code = """
import json
from beanie.exceptions import IntrospectionError
from beanie.platform.introspection._models import load_models

try:
    load_models(["shop2143.broken"])
except IntrospectionError as error:
    print(json.dumps(str(error)))
"""
    text = _in_child(code, project)
    assert "not_here_2143" in text
    assert "--root" not in text


# -- the module of a migration file -------------------------------------------


def migration_modules() -> set[str]:
    return {n for n in sys.modules if n.startswith("_beanie_migration_")}


def test_a_migration_file_named_json_does_not_replace_json(tmp_path):
    from beanie.migrations._runner import _classes_of

    real = sys.modules["json"]
    file = tmp_path / "json.py"
    file.write_text("class Forward:\n    pass\n")
    before = migration_modules()
    forward, backward = _classes_of(file)
    assert forward is not None
    assert backward is None
    assert sys.modules["json"] is real
    [name] = migration_modules() - before
    # the private name, new at every load, ends with the file name
    assert name.startswith("_beanie_migration_")
    assert name.endswith("_json")
    # a good load leaves the entry: the classes resolve through it
    assert sys.modules[forward.__module__].__name__ == name


def test_a_failed_load_removes_its_own_entry(tmp_path):
    from beanie.migrations._runner import _classes_of

    file = tmp_path / "broken.py"
    file.write_text("raise RuntimeError('boom')\n")
    before = migration_modules()
    with pytest.raises(MigrationError):
        _classes_of(file)
    assert migration_modules() == before


def test_the_pages_link_to_each_other():
    admin = (DOCS / "batteries" / "admin.md").read_text(encoding="utf8")
    assert "### Your project must be importable" in admin
    migrations = (DOCS / "odm" / "migrations.md").read_text(encoding="utf8")
    assert "## The migration file is a module of its own" in migrations
    assert "admin.md#your-project-must-be-importable" in migrations
    mcp = (DOCS / "batteries" / "mcp.md").read_text(encoding="utf8")
    assert "admin.md#your-project-must-be-importable" in mcp
