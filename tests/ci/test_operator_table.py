"""BEANI-1879: the page docs/odm/operators.md has a table "MongoDB operator ->
name in `beanie.operators`" for every operator of queries and updates. The
table and the code say the same: a new operator without a row, a row of an
operator that is gone and a wrong name fail this test."""

import importlib
import inspect
import json
import re
from pathlib import Path

from tests.support.process import REPOSITORY

ROOT = REPOSITORY
PAGE = ROOT / "docs" / "odm" / "operators.md"
SURFACE = json.loads(
    (Path(__file__).parent / "public_surface.json").read_text()
)
START = "<!-- operator-table:start -->"
END = "<!-- operator-table:end -->"


def _code() -> dict[str, str]:
    module = importlib.import_module("beanie.operators")
    found: dict[str, str] = {}
    for name in SURFACE["beanie.operators"]:
        operator_class = getattr(module, name)
        operator = getattr(operator_class, "operator", None)
        if not isinstance(operator, str):
            # the first words of the docstring name it: "`$all` matches ..."
            first = re.match(
                r"`?(\$\w+)`?", inspect.getdoc(operator_class) or ""
            )
            operator = first.group(1) if first else None
        if operator:
            found[operator] = name
    return found


def _page() -> dict[str, str]:
    text = PAGE.read_text("utf-8")
    block = text.split(START, 1)[1].split(END, 1)[0]
    rows = re.findall(r"^\| `(\$\w+)` \| `(\w+)` \|$", block, re.M)
    return dict(rows)


def test_every_operator_of_queries_and_updates_has_its_row():
    code, page = _code(), _page()
    assert len(code) > 40
    assert page == code, (
        "docs/odm/operators.md and beanie.operators differ: "
        f"missing in the page {sorted(set(code) - set(page))}, "
        f"not in the code {sorted(set(page) - set(code))}, "
        f"other name {sorted(k for k in set(code) & set(page) if code[k] != page[k])}"
    )
