"""BEANI-2179 (row 791 A): a name of Beanie 2.1.0 or 2.2.0 that has no shim on
v3 is listed in a group row of the migration guide, with its old module. The
inventory is `gone_names_2x.json` (module:name, grouped by cluster)."""

import json
from pathlib import Path

import pytest

from tests.support.process import REPOSITORY

ROOT = REPOSITORY
GUIDE = ROOT / "docs" / "project" / "migrating-from-2x.md"
INVENTORY = json.loads(
    (Path(__file__).parent / "gone_names_2x.json").read_text(encoding="utf-8")
)["clusters"]
HEADING = "### Internal names of Beanie 2 that are gone"


def _rows() -> list[str]:
    text = GUIDE.read_text(encoding="utf-8")
    assert HEADING in text, "the guide has no section for the gone names"
    section = text.split(HEADING, 1)[1].split("\n## ", 1)[0]
    section = section.split("\n### ", 1)[0]
    return [line for line in section.splitlines() if line.startswith("| `")]


def test_the_inventory_is_not_empty():
    assert sum(len(v) for v in INVENTORY.values()) >= 90


@pytest.mark.parametrize(
    "cluster, entry",
    [(c, e) for c, items in sorted(INVENTORY.items()) for e in items],
)
def test_every_gone_name_is_in_a_group_row_with_its_module(cluster, entry):
    module, name = entry.split(":")
    rows = _rows()
    assert any(
        f"`beanie.{module}`" in row and f"`{name}`" in row for row in rows
    ), f"{entry} has no row in the guide"


def test_every_cluster_has_a_row_that_says_there_is_no_replacement():
    rows = _rows()
    assert len(rows) >= len(INVENTORY)
    assert all("no replacement" in row for row in rows)


# A name of 2.2.0 whose old module is gone but that has a public home on v3
# (BEANI-1883 step 2b): the row of the guide names the new import instead of
# saying "no replacement".
PUBLIC_AGAIN = {
    "migrations.models:RunningDirections": (
        "from beanie.migrations import RunningDirections"
    ),
    "odm.cache:LRUCache": "from beanie.cache import LRUCache",
}


@pytest.mark.parametrize("entry, new_import", sorted(PUBLIC_AGAIN.items()))
def test_a_gone_name_with_a_public_home_names_it_in_its_row(entry, new_import):
    module, name = entry.split(":")
    row = next(
        row
        for row in _rows()
        if f"`beanie.{module}`" in row and f"`{name}`" in row
    )
    assert new_import in row, row


@pytest.mark.parametrize("entry, new_import", sorted(PUBLIC_AGAIN.items()))
def test_the_new_import_of_a_gone_name_works(entry, new_import):
    import importlib

    _, name = entry.split(":")
    module = new_import.split()[1]
    assert getattr(importlib.import_module(module), name)
