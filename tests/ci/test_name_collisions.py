"""One name in two public modules is allowed only for one MongoDB operator.

Decision 75 A (BEANI-1887): the name of a public class is the name of the
MongoDB operator it repeats, and the module says the language (`beanie.operators`
for queries and updates, `beanie.agg` for aggregation, `beanie.search` for
Atlas Search). So `Push` may be in `beanie.operators` and in `beanie.agg`. A
name that is two different things in two modules (`Replace`, an event of a
hook, and a text function of an aggregation) is not allowed.

The allowed names are data: `name_collisions.json`. The documentation page
`docs/odm/operators.md` shows the same table, and a test reads the page back
against the data, so the two cannot drift apart.
"""

import importlib
import json
from pathlib import Path

import pytest

from tests.support.process import REPOSITORY

CI = Path(__file__).parent
ROOT = REPOSITORY
SURFACE_FILE = CI / "public_surface.json"
TABLE_FILE = CI / "name_collisions.json"
PAGE = REPOSITORY / "docs" / "odm" / "operators.md"


def shared_names(surface: dict[str, list[str]]) -> dict[str, list[str]]:
    """Each name that two public modules declare as different objects, with
    the modules. The same object in two places (a re-export) is not shared."""
    owners: dict[str, dict[str, object]] = {}
    for module_name, names in surface.items():
        if not names:
            continue
        path = ROOT.joinpath(*module_name.split("."))
        path = (
            path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
        )
        if "warn_old_module(" in path.read_text("utf-8"):
            continue  # an old module of Beanie 2: it only re-exports
        module = importlib.import_module(module_name)
        for name in names:
            owners.setdefault(name, {})[module_name] = getattr(module, name)
    shared = {}
    for name, modules in owners.items():
        first, *rest = modules.values()
        if any(other is not first for other in rest):
            shared[name] = sorted(modules)
    return shared


def problems(
    shared: dict[str, list[str]], table: dict[str, dict[str, str]]
) -> list[str]:
    """What is wrong between the names the modules share and the table."""
    found = []
    for name, modules in sorted(shared.items()):
        if name not in table:
            found.append(
                f"{name!r} is declared by {' and '.join(modules)} as different "
                "objects. A name in two public modules must be one MongoDB "
                "operator in two languages: if it is, add it to "
                "tests/ci/name_collisions.json and docs/odm/operators.md, "
                "otherwise rename one of them."
            )
    for name, row in sorted(table.items()):
        listed = sorted(key for key in row if key.startswith("beanie."))
        if shared.get(name) != listed:
            found.append(
                f"The table says {name!r} is in {' and '.join(listed)}, but the "
                f"public modules share it in {shared.get(name, [])}. Fix the "
                "table or the modules."
            )
    return found


def page_table(text: str) -> dict[str, dict[str, str]]:
    """The rows of the Markdown table of the page: name -> the same shape as
    the data. A `-` cell means the module does not have the name. The table
    of the names of the operators (BEANI-1879) comes after it and is read by
    its own test."""
    text = text.split("<!-- operator-table:start -->")[0]
    rows = [
        [
            cell.strip().replace("`", "")
            for cell in line.strip().strip("|").split("|")
        ]
        for line in text.splitlines()
        if line.startswith("|")
    ]
    header, _separator, *body = rows
    table: dict[str, dict[str, str]] = {}
    for name, operator, *cells in body:
        row = {"operator": operator}
        for module_name, cell in zip(header[2:], cells, strict=True):
            if cell != "-":
                row[module_name] = cell
        table[name] = row
    return table


@pytest.fixture(scope="module")
def table() -> dict[str, dict[str, str]]:
    return json.loads(TABLE_FILE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def shared() -> dict[str, list[str]]:
    surface = json.loads(SURFACE_FILE.read_text(encoding="utf-8"))
    return shared_names(surface)


def test_the_public_modules_share_only_the_names_of_the_table(shared, table):
    assert problems(shared, table) == []


def test_the_hook_event_replace_is_not_a_name_of_an_operator(shared):
    assert "Replace" not in shared


def test_a_name_outside_the_table_is_reported_with_what_to_do():
    found = problems({"Replace": ["beanie.actions", "beanie.agg"]}, {})
    assert len(found) == 1
    assert "'Replace'" in found[0]
    assert "beanie.actions and beanie.agg" in found[0]
    assert "rename" in found[0]


def test_a_row_that_no_two_modules_share_is_reported(table):
    found = problems({}, table)
    assert len(found) == len(table)
    assert all("The table says" in line for line in found)


def test_the_page_shows_the_table_of_the_data(table):
    assert PAGE.exists(), "docs/odm/operators.md is missing"
    assert page_table(PAGE.read_text(encoding="utf-8")) == table
