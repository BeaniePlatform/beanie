"""The old modules of Beanie 2 (`beanie.odm.*`, `beanie.migrations.controllers.*`)
have no stability level on purpose (decision 73 A, tests/ci/test_stability_levels.py
leaves them out). The page versions.md says so, and every one of these modules
is explained on a page: the aliases that warn on deprecated.md, the one removed
class on the migration guide."""

import json
from pathlib import Path

from tests.support.process import REPOSITORY

HERE = Path(__file__).parent
DOCS = REPOSITORY / "docs" / "project"
SURFACE = json.loads((HERE / "public_surface.json").read_text("utf-8"))
LEVELS = json.loads((HERE / "public_stability.json").read_text("utf-8"))
OLD_TREES = ("beanie.odm", "beanie.migrations.controllers")


def _old(module: str) -> bool:
    return any(
        module == tree or module.startswith(tree + ".") for tree in OLD_TREES
    )


def test_no_old_module_has_a_level():
    assert [m for m in LEVELS if _old(m)] == []


def test_versions_names_both_trees_as_outside_the_levels():
    text = (DOCS / "versions.md").read_text("utf-8")
    assert "outside the levels" in text
    for tree in OLD_TREES:
        assert f"`{tree}`" in text, tree


def test_every_old_module_is_on_a_page():
    deprecated = (DOCS / "deprecated.md").read_text("utf-8")
    guide = (DOCS / "migrating-from-2x.md").read_text("utf-8")
    nowhere = [
        module
        for module in SURFACE
        if _old(module) and module not in deprecated and module not in guide
    ]
    assert nowhere == []
