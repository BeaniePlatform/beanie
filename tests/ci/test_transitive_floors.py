"""A runtime extra keeps the safe floor of what its packages pull in (S6-401).

`mcp>=2.3` allows `starlette>=0.27`; the safe version is in
`dependency_floors.json` (a first version without advisories, or a recorded
project pin where the osv list is empty), and the admin extra already holds
it. The row of a package says in `pulled_by` which extras (or `core`) pull it
in through another package; each of them must say the safe bound itself.

The table is fixed on purpose: reading the metadata of the installed packages
gives another answer on each Python and each day (the installed fastapi is
newer than the one the floor allows). The table was made from the metadata of
the lowest allowed direct versions (audit S6-401). It does not find a new
carrier by itself: a package that starts to pull a listed one is added to
`pulled_by`.
"""

import json
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from tests.ci.dependency_bounds import lowest
from tests.support.process import REPOSITORY

ROWS = json.loads(
    Path(__file__).with_name("dependency_floors.json").read_text("utf-8")
)
PROJECT = tomllib.loads((REPOSITORY / "pyproject.toml").read_text("utf-8"))[
    "project"
]
CASES = [
    pytest.param(name, carrier, id=f"{carrier}:{name}")
    for name, row in ROWS.items()
    for carrier in row.get("pulled_by", [])
]


def requirements_of(carrier: str) -> list[Requirement]:
    texts = (
        PROJECT["dependencies"]
        if carrier == "core"
        else PROJECT["optional-dependencies"][carrier]
    )
    return [Requirement(text) for text in texts]


def test_the_table_names_carriers_that_exist() -> None:
    known = {"core", *PROJECT["optional-dependencies"]}
    named = {c for row in ROWS.values() for c in row.get("pulled_by", [])}
    assert named <= known, f"not an extra: {sorted(named - known)}"


@pytest.mark.parametrize("name, carrier", CASES)
def test_a_carrier_holds_the_safe_floor_of_what_it_pulls_in(
    name: str, carrier: str
) -> None:
    safe = Version(ROWS[name]["safe"])
    held = [
        lowest(req)
        for req in requirements_of(carrier)
        if canonicalize_name(req.name) == canonicalize_name(name)
    ]
    assert held, (
        f"[{carrier}] pulls in {name} and does not name it: write "
        f"{name}>={safe}"
    )
    bound = held[0]
    assert bound is not None, f"[{carrier}] {name} has no lower bound"
    assert bound >= safe, (
        f"[{carrier}] allows {name} {bound}, below the safe floor {safe}"
    )
