"""BEANI-833 (decision 241, confirmed by Roman 2026-12-04, row 770 A): a module
is public only if the docs name it as the home of a topic, or it is the
boundary of an optional dependency, or it is a program entry. The three checks
of the audit run on the closed list in public_surface.json:

1. no public module without names;
2. no public module whose names the parent module already exports;
3. no public module named `errors`.

The old paths kept for compatibility (shims) are outside the rules: they are
the modules of the table beanie/_renames.json (kind other than "removed") that no entry names as a new home, and
the packages of the old trees beanie.odm and beanie.migrations.controllers
that hold them. `beanie.platform.access` is reserved for the access names (decision
222-1) and may stay empty."""

import json
import tomllib
from pathlib import Path

from beanie import _renames
from tests.support.process import REPOSITORY

SURFACE = json.loads(
    Path(__file__).with_name("public_surface.json").read_text("utf-8")
)
OLD_TREES = ("beanie.odm", "beanie.migrations.controllers")
RESERVED = {"beanie.platform.access"}
# Packages that hold no public name on purpose: the platform namespace group
# itself and the folder of the program entries (BEANI-1888).
EMPTY_BY_DESIGN = {
    "beanie.executors",
    "beanie.platform",
}


def _is_a_shim(module: str) -> bool:
    return module in _shim_modules() or any(
        module == tree or module.startswith(tree + ".") for tree in OLD_TREES
    )


def _shim_modules() -> set[str]:
    entries = [e for e in _renames.load() if e.kind != "removed"]
    homes = {e.new_module for e in entries}
    return {e.old_module for e in entries if e.old_module not in homes}


def _own_modules() -> dict[str, list[str] | None]:
    return {
        name: names
        for name, names in SURFACE.items()
        if not _is_a_shim(name)
        and name not in RESERVED
        and name not in EMPTY_BY_DESIGN
    }


def test_no_public_module_has_no_names():
    empty = sorted(name for name, names in _own_modules().items() if not names)
    assert empty == []


def test_no_public_module_only_repeats_the_names_of_its_parent():
    repeated = []
    for name, names in _own_modules().items():
        parent = name.rpartition(".")[0]
        if not names or parent not in SURFACE:
            continue
        if set(names) <= set(SURFACE[parent] or []):
            repeated.append(name)
    assert sorted(repeated) == []


def test_no_public_module_is_named_errors():
    named = sorted(
        name for name in SURFACE if name.rpartition(".")[2] == "errors"
    )
    assert named == []


def test_the_rules_know_the_shim_trees_and_the_reserved_module():
    assert _is_a_shim("beanie.odm.documents")
    assert _is_a_shim("beanie.odm")
    assert not _is_a_shim("beanie.exceptions")
    assert "beanie.platform.access" not in _own_modules()


ROOT = REPOSITORY
# pages that name the old paths of 2.x or the history: a module named only
# there is not named as the home of a topic
HISTORY_PAGES = ("changelog.md", "migrating-from-2x.md", "deprecated.md")


def _docs_text() -> str:
    return "\n".join(
        page.read_text("utf-8")
        for page in sorted((ROOT / "docs").rglob("*.md"))
        if page.name not in HISTORY_PAGES
    )


def _program_entries() -> set[str]:
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))[
        "project"
    ]["scripts"]
    return {target.partition(":")[0] for target in scripts.values()}


def _is_the_boundary_of_an_optional_library(module: str) -> bool:
    """The module (or its package file) imports the guard of
    `beanie._optional`: it is where a missing extra is reported."""
    base = ROOT.joinpath(*module.split("."))
    for path in (base.with_suffix(".py"), base / "__init__.py"):
        if path.is_file() and "beanie._optional" in path.read_text("utf-8"):
            return True
    return False


def test_a_public_module_is_named_by_the_docs_or_is_a_boundary_or_an_entry():
    """Row 770 A: public only if the docs name it as the home of a topic, or
    it is the boundary of an optional dependency, or it is a program entry."""
    text = _docs_text()
    entries = _program_entries()
    unjustified = sorted(
        name
        for name in _own_modules()
        if name != "beanie"
        and name not in text
        and name not in entries
        and not _is_the_boundary_of_an_optional_library(name)
    )
    assert unjustified == []
