"""BEANI-1902 (decision 86 A of Roman): the formats that another program or
the database sees are constants in enums (StrEnum for text, IntEnum for
numbers), registered with `beanie._wire.wire(area)`, and their names and
values are a snapshot, tests/ci/wire_surface.json. The value of a member is
the promise; the name of a member is internal.

A change of the snapshot is on purpose: run
    BEANIE_UPDATE_SURFACE=1 python -m pytest tests/ci/test_wire_surface.py
and write a line in the changelog (docs/project/changelog.md).

This test reads: the snapshot against the code (what changed, old value and
new value), the uniqueness of the values inside one enum, the numbers that
two enums of different areas share (they are listed in the snapshot, so a new
overlap shows), and that a text value of an enum registered with
`literals=True` is not written as a literal anywhere else in `beanie/`
(the whole string, equal to the value: `"RUNNING"`, a dict key or value, a
comparison; a longer text that holds the word is not looked at).
"""

import ast
import enum
import importlib
import json
import os
import pkgutil
import warnings
from pathlib import Path
from typing import Any

import pytest

import beanie
from beanie._wire import REGISTRY

ROOT = Path(beanie.__file__).parent
SNAPSHOT = Path(__file__).with_name("wire_surface.json")


def _import_everything() -> None:
    """Every module of the package, so that every `@wire` has run. A module
    of an optional extra that is not installed is left out."""
    with warnings.catch_warnings():
        # the old 2.x paths warn when they are imported
        warnings.simplefilter("ignore", DeprecationWarning)
        for module in pkgutil.walk_packages(beanie.__path__, "beanie."):
            try:
                importlib.import_module(module.name)
            except ImportError as error:
                if (error.name or "beanie").split(".")[0] == "beanie":
                    raise
                continue


def _members(cls: type[enum.Enum]) -> dict[str, Any]:
    return {name: member.value for name, member in cls.__members__.items()}


def _current() -> dict[str, Any]:
    _import_everything()
    areas: dict[str, dict[str, Any]] = {}
    for entry in REGISTRY:
        cls = entry.cls
        kind = "IntEnum" if issubclass(cls, enum.IntEnum) else "StrEnum"
        areas.setdefault(entry.area, {})[
            f"{cls.__module__}.{cls.__qualname__}"
        ] = {"kind": kind, "members": _members(cls)}
    return {"areas": areas, "shared_numbers": _shared_numbers()}


def _shared_numbers() -> dict[str, list[str]]:
    """A number that two IntEnums of different areas both use (-32002 is
    RESOURCE_NOT_FOUND in MCP and LIMIT in the protocol of the notebook):
    each lives in its own space of a protocol, and the overlap is said."""
    owners: dict[int, set[str]] = {}
    for entry in REGISTRY:
        if issubclass(entry.cls, enum.IntEnum):
            for member in entry.cls:
                owners.setdefault(int(member), set()).add(
                    f"{entry.area}:{entry.cls.__qualname__}"
                )
    return {
        str(number): sorted(names)
        for number, names in sorted(owners.items())
        if len({name.split(":")[0] for name in names}) > 1
    }


def differences(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """What changed, one line each, with the old and the new value."""
    lines: list[str] = []
    for area in sorted(set(old["areas"]) | set(new["areas"])):
        before, after = old["areas"].get(area, {}), new["areas"].get(area, {})
        for enum_name in sorted(set(before) | set(after)):
            one, two = before.get(enum_name), after.get(enum_name)
            if one is None:
                lines.append(f"{area}: new format enum {enum_name}")
                continue
            if two is None:
                lines.append(f"{area}: format enum gone: {enum_name}")
                continue
            if one["kind"] != two["kind"]:
                lines.append(
                    f"{enum_name}: was {one['kind']}, now {two['kind']}"
                )
            for name in sorted(set(one["members"]) | set(two["members"])):
                was, now = one["members"].get(name), two["members"].get(name)
                if was != now:
                    lines.append(
                        f"{enum_name}.{name}: value was {was!r}, now {now!r}"
                    )
    if old["shared_numbers"] != new["shared_numbers"]:
        lines.append(
            f"shared numbers were {old['shared_numbers']}, now "
            f"{new['shared_numbers']}"
        )
    return lines


def test_the_wire_formats_are_the_snapshot():
    current = _current()
    if os.environ.get("BEANIE_UPDATE_SURFACE"):
        SNAPSHOT.write_text(
            json.dumps(current, indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        pytest.skip("wire_surface.json rewritten")
    changed = differences(json.loads(SNAPSHOT.read_text("utf-8")), current)
    assert not changed, (
        "A format that another program or the database sees changed:\n  "
        + "\n  ".join(changed)
        + "\nIf it is on purpose, run BEANIE_UPDATE_SURFACE=1 python -m "
        "pytest tests/ci/test_wire_surface.py and write a line in the "
        "changelog."
    )


def test_the_difference_names_old_and_new_value():
    old = {
        "areas": {"a": {"m.E": {"kind": "StrEnum", "members": {"X": "x"}}}},
        "shared_numbers": {},
    }
    new = {
        "areas": {"a": {"m.E": {"kind": "StrEnum", "members": {"X": "y"}}}},
        "shared_numbers": {},
    }
    (line,) = differences(old, new)
    assert "'x'" in line
    assert "'y'" in line
    assert "m.E.X" in line


def test_the_values_of_one_enum_are_unique():
    _import_everything()
    assert REGISTRY, "no enum is registered with @wire"
    for entry in REGISTRY:
        values = [member.value for member in entry.cls]
        assert len(values) == len(set(values)), (
            f"{entry.cls.__qualname__} has two members with one value"
        )
        # an alias is a member that is not iterated: the names differ
        aliases = [
            name
            for name, member in entry.cls.__members__.items()
            if member.name != name
        ]
        assert not aliases, (
            f"{entry.cls.__qualname__}: {aliases} repeat a value of another "
            "member"
        )


def test_every_registered_class_is_a_str_or_int_enum():
    _import_everything()
    for entry in REGISTRY:
        assert issubclass(entry.cls, enum.StrEnum | enum.IntEnum), (
            f"{entry.cls.__qualname__}: a wire format is a StrEnum or an "
            "IntEnum"
        )


# where a text value of a format enum is still written as a literal: only
# gets shorter
LITERALS_LEFT: dict[str, set[str]] = {
    # the value of LinkTypes.DIRECT, an enum of another meaning, not the
    # type of a dependency of a task
    "DependencyType": {"DependencyType:_odm/fields/link.py:DIRECT"},
    # the packages that the move to beanie.platform (BEANI-1888) changes:
    # they take the names from the enum when they move
    "EnvName": {
        "EnvName:platform/admin/_notebook_runner.py:BEANIE_NOTEBOOK_DATABASE",
        "EnvName:platform/admin/_notebook_runner.py:BEANIE_NOTEBOOK_DSN",
        "EnvName:platform/admin/_notebook_runner.py:BEANIE_NOTEBOOK_MODELS",
        "EnvName:platform/admin/_notebooks.py:BEANIE_NOTEBOOK_DATABASE",
        "EnvName:platform/admin/_notebooks.py:BEANIE_NOTEBOOK_DSN",
        "EnvName:platform/admin/_notebooks.py:BEANIE_NOTEBOOK_MODELS",
    },
}


def _literals(
    entry_values: set[str], skip: Path, lines: range
) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for path in sorted(ROOT.rglob("*.py")):
        own = path.resolve() == skip.resolve()
        tree = ast.parse(path.read_text("utf-8"))
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(
                node,
                ast.Module
                | ast.ClassDef
                | ast.FunctionDef
                | ast.AsyncFunctionDef,
            )
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value in entry_values
                and id(node) not in docstrings
                and not (own and node.lineno in lines)
            ):
                found.setdefault(str(path.relative_to(ROOT)), set()).add(
                    node.value
                )
    return found


def test_a_text_value_is_not_written_as_a_literal_elsewhere():
    _import_everything()
    for entry in REGISTRY:
        if not entry.literals:
            continue
        values = {m.value for m in entry.cls if isinstance(m.value, str)}
        found = _literals(
            values, skip=Path(entry.file), lines=range(*entry.lines)
        )
        left = {
            f"{entry.cls.__qualname__}:{where}:{value}"
            for where, items in found.items()
            for value in items
        }
        allowed = LITERALS_LEFT.get(entry.cls.__qualname__, set())
        assert left <= allowed, (
            f"a literal of a wire value: {sorted(left - allowed)}"
        )
        assert allowed <= left, (
            f"remove from LITERALS_LEFT: {sorted(allowed - left)}"
        )
