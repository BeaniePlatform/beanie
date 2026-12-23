"""The map table of the migration guide lists, under "old import", only
names that the 2.2.0 root really exported (BEANI-252 parity check, part D).

A name that is new in 3.0 has no old import: `from beanie import NAME` is an
ImportError without a warning. The table must not promise a warning for it.
"""

import json
import re

from tests.support.process import REPOSITORY

REPO = REPOSITORY
GUIDE = REPO / "docs" / "project" / "migrating-from-2x.md"
RENAMES = REPO / "beanie" / "_renames.json"


def _table_names() -> set[str]:
    text = GUIDE.read_text(encoding="utf-8")
    start = text.index("| Group | New module |")
    end = text.index("\n\n", start)
    names: set[str] = set()
    for row in text[start:end].splitlines()[2:]:
        last_cell = row.rsplit("|", 2)[-2]
        if "exceptions" in row:
            continue
        names.update(re.findall(r"`(\w+)`", last_cell))
    return names


def test_every_name_of_the_map_table_has_an_old_root_row() -> None:
    entries = json.loads(RENAMES.read_text(encoding="utf-8"))["entries"]
    old_root = {e["old_name"] for e in entries if e["old_module"] == "beanie"}
    table = _table_names()
    assert table
    assert table - old_root == set()


def test_the_page_names_every_new_name_outside_the_table() -> None:
    text = GUIDE.read_text(encoding="utf-8")
    for name in ("Sensitive", "Frame", "Database", "SkipActionsOn"):
        assert f"`{name}`" in text
