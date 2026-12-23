"""BEANI-2063: the query layer (`beanie/_odm/queries`) does not import the
model layer (`beanie/_odm/interfaces`, the methods that `Document` and `View`
get). The mixins that queries are built from live in `queries`; `interfaces`
imports `queries`, never the other way, so no import order can break.
Mutation: add `from beanie._odm.interfaces.find import FindModelInterface` to
a module of `queries` and this test names it."""

import ast
import os
from pathlib import Path

import pytest

from tests.support.process import REPOSITORY, run_python

ROOT = REPOSITORY
QUERIES = REPOSITORY / "beanie" / "_odm" / "queries"
MODEL_LAYER = "beanie._odm.interfaces"


def imported(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def test_no_module_of_the_query_layer_imports_the_model_layer():
    found = {
        str(path.relative_to(QUERIES)): sorted(
            name for name in imported(path) if name.startswith(MODEL_LAYER)
        )
        for path in QUERIES.rglob("*.py")
    }
    found = {path: names for path, names in found.items() if names}

    assert found == {}


def modules_of_the_two_layers() -> list[str]:
    root = ROOT
    names = []
    for folder in (QUERIES, QUERIES.parent / "interfaces"):
        for path in sorted(folder.rglob("*.py")):
            relative = path.relative_to(root).with_suffix("")
            parts = relative.parts
            if parts[-1] == "__init__":
                parts = parts[:-1]
            names.append(".".join(parts))
    return names


@pytest.mark.parametrize("module", modules_of_the_two_layers())
def test_each_module_of_the_two_layers_imports_first_in_a_fresh_interpreter(
    module,
):
    """No import order is needed: whichever module comes first works."""
    done = run_python(
        f"import {module}",
        cwd=REPOSITORY,
        env={**os.environ, "PYTHONWARNINGS": "ignore"},
        isolated=False,
    )

    assert done.returncode == 0, done.stderr[-400:]
