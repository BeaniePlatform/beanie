"""The lower bound of a dependency has no known vulnerability (BEANI-1933).

Roman, 2026-12-02: "Нам секьюрити проблемы не нужны в зависимостях". A bound
such as `jinja2>=3.0.3` lets a user install a version with published
advisories. dependency_floors.json holds, for every package that had advisories
at its old bound (checked on osv.dev), the first version with none; this test
fails when a bound in pyproject.toml or notebook/pyproject.toml is lower, and
when a package has no bound at all. The scan of all bounds against OSV is a
separate guard (BEANI-1934).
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

ROOT = REPOSITORY
FLOORS = json.loads(
    Path(__file__).with_name("dependency_floors.json").read_text("utf-8"),
)
FLOORS = {canonicalize_name(name): row for name, row in FLOORS.items()}


def requirements() -> list[tuple[str, str, Requirement]]:
    found = []
    for path in ("pyproject.toml",):
        project = tomllib.loads((ROOT / path).read_text("utf-8"))["project"]
        groups = {"required": project.get("dependencies", [])}
        groups.update(project.get("optional-dependencies", {}))
        for group, texts in groups.items():
            for text in texts:
                found.append((path, group, Requirement(text)))
    return found


CASES = [
    pytest.param(path, group, requirement, id=f"{group}:{requirement}")
    for path, group, requirement in requirements()
    if canonicalize_name(requirement.name) in FLOORS
]


@pytest.mark.parametrize("path, group, requirement", CASES)
def test_a_bound_is_at_or_above_the_first_version_without_advisories(
    path, group, requirement
):
    row = FLOORS[canonicalize_name(requirement.name)]
    bound = lowest(requirement)
    assert bound is not None, (
        f"{requirement} in {path} has no lower bound: use "
        f">={row['safe']} (advisories: {', '.join(row['osv'][:3])}...)"
    )
    assert bound >= Version(row["safe"]), (
        f"{requirement} in {path} allows {bound}, which has advisories "
        f"({', '.join(row['osv'][:3])}...): use >={row['safe']}"
    )


def test_every_package_of_the_list_is_still_a_dependency():
    names = {canonicalize_name(r.name) for _, _, r in requirements()}
    assert set(FLOORS) <= names


def _matching_requirements(group: str, package: str) -> list[Requirement]:
    target = canonicalize_name(package)
    return [
        req
        for _, req_group, req in requirements()
        if req_group == group and canonicalize_name(req.name) == target
    ]


@pytest.mark.parametrize(
    "group, package, min_floor, upper_cap",
    [
        ("encryption", "pymongocrypt", "1.21.4", "2.0.0"),
        ("auth-auth0", "aiohttp", "3.14.4", None),
        ("auth-okta", "aiohttp", "3.14.4", None),
        ("test", "aiohttp", "3.14.4", None),
        ("doc", "black", "26.10.1", None),
    ],
)
def test_security_floor_is_pinned_unconditionally_in_extra(
    group: str,
    package: str,
    min_floor: str,
    upper_cap: str | None,
):
    matches = _matching_requirements(group, package)
    expected_spec = (
        f"{package}>={min_floor},<{upper_cap}"
        if upper_cap is not None
        else f"{package}>={min_floor}"
    )
    assert len(matches) == 1, (
        f"pyproject.toml [{group}] must have exactly one {expected_spec} "
        f"entry, found {matches!r}"
    )
    req = matches[0]
    assert req.marker is None, (
        f"{req} in [{group}] must not have an environment marker"
    )
    bound = lowest(req)
    assert bound is not None, (
        f"{package} in [{group}] must have a lower bound, got {req}"
    )
    assert bound >= Version(min_floor), (
        f"{package} in [{group}] must be >={min_floor}, got {req}"
    )
    if upper_cap is not None:
        cap = Version(upper_cap)
        has_upper_cap = any(
            (s.operator == "<" and Version(s.version) <= cap)
            or (s.operator == "<=" and Version(s.version) < cap)
            for s in req.specifier
        )
        assert has_upper_cap, (
            f"{package} in [{group}] must have an upper bound <{upper_cap}, "
            f"got {req}"
        )
        assert cap not in req.specifier, (
            f"{package} in [{group}] must exclude {upper_cap}, got {req}"
        )
    pkg = canonicalize_name(package)
    assert pkg in FLOORS, (
        f"tests/ci/dependency_floors.json must record {package}"
    )
    floor_safe = Version(FLOORS[pkg]["safe"])
    assert floor_safe >= Version(min_floor)
    assert bound >= floor_safe


@pytest.mark.parametrize(
    "package, min_safe, required_advisory",
    [
        ("pymongocrypt", "1.21.4", "GHSA-2xqv-j3jp-fg52"),
        ("aiohttp", "3.14.4", None),
        ("black", "26.10.1", None),
    ],
)
def test_dependency_floors_json_records_security_rationale(
    package: str,
    min_safe: str,
    required_advisory: str | None,
):
    pkg = canonicalize_name(package)
    assert pkg in FLOORS, (
        f"{package} missing from tests/ci/dependency_floors.json"
    )
    row = FLOORS[pkg]
    assert Version(row["safe"]) >= Version(min_safe), (
        f"{package} safe floor in dependency_floors.json is {row['safe']}, "
        f"expected >={min_safe}"
    )
    advisories = row.get("osv")
    assert isinstance(advisories, list), (
        f"{package} in dependency_floors.json must list osv advisory IDs"
    )
    assert len(advisories) > 0, (
        f"{package} in dependency_floors.json must have non-empty osv "
        "advisory IDs"
    )
    for advisory_id in advisories:
        assert isinstance(advisory_id, str), (
            f"unexpected advisory ID {advisory_id!r} for {package}"
        )
        assert advisory_id.startswith(("GHSA-", "PYSEC-", "CVE-")), (
            f"unexpected advisory ID {advisory_id!r} for {package}"
        )
    if required_advisory is not None:
        assert required_advisory in advisories, (
            f"{package} in dependency_floors.json must include "
            f"{required_advisory}"
        )
    was = row.get("was")
    assert isinstance(was, str), (
        f"{package} in dependency_floors.json must record 'was'"
    )
    assert was, (
        f"{package} in dependency_floors.json must record non-empty 'was'"
    )
