"""The lower bound of a dependency installs on every supported Python
(BEANI-1941, decision 114 A: a bound is a version that installs).

`pandas>=2.0` has no wheel for Python 3.13 (the first one is 2.2.3), 3.14
(2.3.3) or 3.15 (3.0.6): a user who installs the lowest allowed version
there gets a build from source that fails. wheel_floors.json holds, for the
packages with a native wheel, the first release that has a wheel for each
Python minor of `requires-python` (read from pypi.org, see the file). For each
Python, every requirement of such a package that applies to it (its marker is
true there) must not go below that release, and one must apply.
"""

import json
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

from tests.ci.dependency_bounds import lowest
from tests.support.process import REPOSITORY

ROOT = REPOSITORY
DATA = json.loads(
    Path(__file__).with_name("wheel_floors.json").read_text("utf-8")
)
FIRST_WHEEL = {
    canonicalize_name(name): row for name, row in DATA["first_wheel"].items()
}
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))[
    "project"
]


def pythons() -> list[str]:
    """The minors that `requires-python` allows (3.11 to 3.15)."""
    allowed = SpecifierSet(PROJECT["requires-python"])
    return [f"3.{minor}" for minor in range(8, 20) if f"3.{minor}" in allowed]


def groups() -> dict[str, list[Requirement]]:
    found = {"required": PROJECT.get("dependencies", [])}
    found.update(PROJECT.get("optional-dependencies", {}))
    return {
        group: [Requirement(text) for text in texts]
        for group, texts in found.items()
    }


CASES = [
    pytest.param(group, name, python, id=f"{group}:{name}:{python}")
    for group, requirements in groups().items()
    for name in sorted({canonicalize_name(r.name) for r in requirements})
    if name in FIRST_WHEEL
    for python in pythons()
]


@pytest.mark.parametrize("group, name, python", CASES)
def test_the_lowest_allowed_version_has_a_wheel_for_the_python(
    group, name, python
):
    first = Version(FIRST_WHEEL[name][python])
    environment = {
        "python_version": python,
        "python_full_version": f"{python}.0",
    }
    applying = [
        r
        for r in groups()[group]
        if canonicalize_name(r.name) == name
        and (r.marker is None or r.marker.evaluate(environment))
    ]
    assert applying, (
        f"{name} in {group} has no requirement for Python {python}: add one "
        f"with a marker, for example `{name}>={first}; python_version "
        f">= '{python}'`"
    )
    for requirement in applying:
        bound = lowest(requirement)
        assert bound is not None, (
            f"{requirement} in {group} has no lower bound"
        )
        assert bound >= first, (
            f"{requirement} in {group} allows {bound}, which has no wheel for "
            f"Python {python} (the first one is {first}): use "
            f">={first} for that Python, with a marker"
        )


def test_the_list_names_only_dependencies_and_all_pythons():
    names = {
        canonicalize_name(r.name)
        for requirements in groups().values()
        for r in requirements
    }
    assert set(FIRST_WHEEL) <= names
    for row in FIRST_WHEEL.values():
        assert set(row) == set(pythons())
