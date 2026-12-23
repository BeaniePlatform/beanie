"""The public surface of the package is a closed list (#565, #570).

A module is public when no part of its dotted path starts with an underscore.
A public name is a name in `__all__` of a public module (or, when the module
has no `__all__`, a class or function defined in it).

The list lives in public_surface.json. Adding a public module or a public name
fails this test until the new name is added to the list on purpose, so every
new public name gets a place in the module map (#570) and a line in the docs.
Removing one fails too, so the list never goes stale.

To update the list after a decision:
    BEANIE_UPDATE_SURFACE=1 python -m pytest tests/ci/test_public_surface.py
"""

import importlib
import json
import os
import warnings
from pathlib import Path

import pytest

from tests.ci.optional_imports import raised
from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"
SURFACE = Path(__file__).with_name("public_surface.json")
RENAMES = ROOT / "_renames.json"


def _public_modules() -> list[str]:
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        parts = list(path.relative_to(ROOT.parent).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if len(parts) == 1:
            found.append("beanie")
            continue
        if any(part.startswith("_") for part in parts):
            continue
        name = ".".join(parts)
        found.append(name)
    return found


def _names(module) -> list[str]:
    declared = getattr(module, "__all__", None)
    if declared is not None:
        return sorted(declared)
    names = []
    for name, value in vars(module).items():
        if name.startswith("_"):
            continue
        if getattr(value, "__module__", None) != module.__name__:
            continue
        if isinstance(value, type) or callable(value):
            names.append(name)
    return sorted(names)


def _path_of(name: str) -> Path:
    path = ROOT.parent.joinpath(*name.split("."))
    return path / "__init__.py" if path.is_dir() else path.with_suffix(".py")


def _old_modules() -> list[str]:
    """The modules of Beanie 2 that still import and warn: the file calls
    warn_old_module. A live package that only lost some names (beanie.auth)
    is not one."""
    return [
        name
        for name in _public_modules()
        if "warn_old_module(" in _path_of(name).read_text(encoding="utf-8")
    ]


def _import(name: str):
    """Import a public module. A failure is a failure of the test: no module
    is skipped because it does not import. An old module warns on import;
    the warning is checked by its own test, here it is only silenced."""
    with warnings.catch_warnings():
        if name in _old_modules():
            warnings.simplefilter("ignore", DeprecationWarning)
        return importlib.import_module(name)


def _current() -> dict[str, list[str]]:
    return {name: _names(_import(name)) for name in _public_modules()}


def test_every_public_module_imports():
    broken = {}
    for name in _public_modules():
        try:
            _import(name)
        except Exception as error:  # the report names every module
            broken[name] = f"{type(error).__name__}: {error}"
    assert not broken, f"Public modules that do not import: {broken}"


def test_a_public_module_with_names_declares_all():
    lacking = [
        name
        for name in _public_modules()
        if not hasattr(_import(name), "__all__") and _names(_import(name))
    ]
    assert not lacking, (
        f"These public modules define public names and have no `__all__`: "
        f"{lacking}. Declare the list, so the surface is what the module "
        "says and not what a guess finds."
    )


def test_an_old_module_is_in_the_rename_list():
    entries = json.loads(RENAMES.read_text(encoding="utf-8"))["entries"]
    listed = {e["old_module"] for e in entries}
    assert set(_old_modules()) <= listed, sorted(set(_old_modules()) - listed)


def test_every_move_entry_in_renames_is_reachable_on_its_old_module():
    entries = json.loads(RENAMES.read_text(encoding="utf-8"))["entries"]
    stale = [
        f"{e['old_module']}:{e['old_name']}"
        for e in entries
        if e["old_module"] == "beanie.odm.fields"
        and e["old_name"] == "ExpressionField"
    ]
    assert stale == [], f"Stale ExpressionField rename entry: {stale}"

    unreachable = []
    for entry in entries:
        if entry["kind"] != "move":
            continue
        module = _import(entry["old_module"])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            if not hasattr(module, entry["old_name"]):
                unreachable.append(
                    f"{entry['old_module']}:{entry['old_name']}"
                )
    assert unreachable == [], (
        f"Unreachable move entries in _renames.json: {unreachable}"
    )


@pytest.mark.parametrize("name", _old_modules())
def test_an_old_module_warns_and_still_imports(name):
    # a fresh interpreter imports it for the first time, so it warns
    found = raised(
        set(),
        f"""
        import importlib, warnings
        warnings.simplefilter("error")
        try:
            importlib.import_module({name!r})
        except DeprecationWarning as warning:
            assert {name!r} in str(warning)
        else:
            raise AssertionError("no DeprecationWarning")
        warnings.simplefilter("ignore")
        importlib.import_module({name!r})
        """,
    )
    assert found is None, found


def test_public_surface_is_the_closed_list():
    current = _current()
    if os.environ.get("BEANIE_UPDATE_SURFACE"):
        SURFACE.write_text(
            json.dumps(current, indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        pytest.skip("public_surface.json rewritten")
    expected = json.loads(SURFACE.read_text(encoding="utf-8"))

    new_modules = sorted(set(current) - set(expected))
    gone_modules = sorted(set(expected) - set(current))
    assert not new_modules, (
        f"New public module (no leading underscore): {new_modules}. Name it "
        "with an underscore if it is implementation, or give it a place in "
        "the module map (#570) and add it to tests/ci/public_surface.json."
    )
    assert not gone_modules, (
        f"Public module removed or renamed: {gone_modules}; "
        "update public_surface.json"
    )

    for name, names in current.items():
        want = expected[name]
        assert want is not None, f"{name} has no list in public_surface.json"
        added = sorted(set(names) - set(want))
        removed = sorted(set(want) - set(names))
        assert not added, (
            f"New public name in {name}: {added}. Give it an underscore, or "
            "document it, give it a place in the module map (#570) and add it "
            "to tests/ci/public_surface.json."
        )
        assert not removed, (
            f"Public name gone from {name}: {removed}; "
            "update public_surface.json"
        )
