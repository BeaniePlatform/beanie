"""BEANI-1889 (decision 74 D of Roman, "as in Pydantic", changed by row 846
B of Roman, 2026-12-06): a public class or function says it lives in a public
module: its `__module__` is a public path of the snapshot and has no `_`
segment.

The code may be written in a private part of that module (row 846 B): a
private submodule of a public package (`beanie/exceptions/_core.py` for
`beanie.exceptions`), or the private home of a public module that has none
(`beanie/_odm/operators` for `beanie.operators`). The `__module__` is then
rewritten to the public path, Pydantic style. The table PRIVATE_HOMES is the
one place that names those homes; a rewritten name must be written in the
public file, in the folder of the public package, or in a home of the table
(the rewrite may not hide a name that is defined somewhere else)."""

import ast
import importlib
import json
import types
import warnings
from pathlib import Path

import beanie.auth
from beanie import _renames
from tests.support.process import REPOSITORY

HERE = Path(__file__).parent
ROOT = REPOSITORY / "beanie"
SURFACE = json.loads((HERE / "public_surface.json").read_text("utf-8"))
OLD_TREES = ("beanie.odm", "beanie.migrations.controllers")

# public module -> the private homes (a folder or a file, under beanie/) where
# its names may be written when they are not in the public file or package
PRIVATE_HOMES = {
    "beanie": ["_odm"],
    "beanie.platform.access": [
        "_modes.py",
        "_rights.py",
        "_rights_patterns.py",
    ],
    "beanie.actions": ["_odm"],
    "beanie.agg": ["_odm/functions.py", "_odm/expressions.py"],
    "beanie.bulk": ["_odm"],
    "beanie.cache": ["_odm"],
    "beanie.database": ["_odm"],
    "beanie.documents": ["_odm"],
    "beanie.fields": ["_odm", "_encryption/_client.py"],
    "beanie.operators": ["_odm/operators"],
    "beanie.queries": ["_odm"],
    "beanie.settings": ["_odm"],
}


# Packages that are new in 3.0 and have no public home for their classes yet
# (the work of BEANI-1883 and 1880): their names say a private module. They
# were skipped before through the rename rows of the 3.0 development builds
# (decision 967 B removed those rows); the table keeps the same skip in the
# open, and it only shrinks.
HOMES_NOT_PUBLISHED_YET = (
    "beanie.platform.admin",
    "beanie.auth",
    "beanie.auth.oauth",
    "beanie.auth.starlette",
    "beanie.charts",
)


def _is_a_shim(module: str) -> bool:
    entries = [e for e in _renames.load() if e.kind != "removed"]
    homes = {e.new_module for e in entries}
    old = {e.old_module for e in entries if e.old_module not in homes}
    return (
        module in old
        or module in HOMES_NOT_PUBLISHED_YET
        or any(
            module == tree or module.startswith(tree + ".")
            for tree in OLD_TREES
        )
    )


def _public_values():
    """(public module, name, value) of every class and function listed."""
    for module, names in SURFACE.items():
        if not names or _is_a_shim(module):
            continue
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            imported = importlib.import_module(module)
        for name in names:
            value = getattr(imported, name, None)
            if isinstance(value, (type, types.FunctionType)):
                yield module, imported, name, value


def test_every_public_name_says_it_lives_in_a_public_module():
    bad = [
        f"{module}:{name} says {value.__module__}"
        for module, _, name, value in _public_values()
        if (value.__module__ or "").startswith("beanie")
        and any(part.startswith("_") for part in value.__module__.split("."))
    ]
    assert bad == [], bad


def test_browser_settings_reports_the_auth_package_as_its_module() -> None:
    assert beanie.auth.BrowserSettings.__module__ == "beanie.auth"


def _written_in(paths: list[Path], name: str) -> bool:
    """Whether a file of `paths` (files, or folders read below) has a top
    level class or function of this name."""
    files: list[Path] = []
    for path in paths:
        files += sorted(path.rglob("*.py")) if path.is_dir() else [path]
    for path in files:
        tree = ast.parse(path.read_text("utf-8"))
        if any(
            isinstance(
                node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            )
            and node.name == name
            for node in tree.body
        ):
            return True
    return False


def test_a_public_name_is_written_in_its_module_its_package_or_its_home():
    """The rewrite of `__module__` (row 846 B) may not hide a name that is
    defined somewhere else. `getsourcefile` would answer with the public
    module (the `__module__` is rewritten), so the files are read."""
    wrong = []
    for module, imported, name, value in _public_values():
        if value.__module__ != module:
            continue
        where = [Path(imported.__file__)]
        if (Path(imported.__file__).name) == "__init__.py":
            where = [Path(imported.__file__).parent]
        where += [ROOT / home for home in PRIVATE_HOMES.get(module, [])]
        if not _written_in(where, value.__name__):
            wrong.append(f"{module}:{name} is not written in {where}")
    assert wrong == [], wrong


def test_the_homes_of_the_table_exist():
    missing = [
        f"{module}: {home}"
        for module, homes in PRIVATE_HOMES.items()
        for home in homes
        if not (ROOT / home).exists()
    ]
    assert missing == []
    assert set(PRIVATE_HOMES) <= set(SURFACE)
