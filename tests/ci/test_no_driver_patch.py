"""BEANI-2100: the bulk writer tests get their failures from a real server (a
`failCommand` fail point), not from a replaced method of the driver. The rule
is that `monkeypatch` is for environment variables only. This scan finds a
write (setattr, delattr, setitem, delitem, patch.object) of a driver class or
of the `bulk` module, or of any name imported from `beanie` (BEANI-2118), in
the tests of the bulk writer and the G1 contract, also
through the dotted text ("pymongo.asynchronous.collection.AsyncCollection")."""

import ast
from collections.abc import Set
from pathlib import Path

from tests.support.process import REPOSITORY

TESTS = REPOSITORY / "tests"
AREAS = ["bulk_writer", "g1_contract"]
WRITES = {
    "setattr",
    "delattr",
    "setitem",
    "delitem",
    "object",
    "patch",
    "multiple",
    "dict",
}
DRIVER = {
    "AsyncMongoClient",
    "AsyncCollection",
    "AsyncDatabase",
    "AsyncCursor",
    "AsyncClientSession",
    "bulk",
}


def aliases_of(tree: ast.AST) -> dict[str, str]:
    """What a name that an import gave stands for: `import X as Y` and
    `from M import X as Y` map Y to X."""
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom | ast.Import):
            for name in node.names:
                if name.asname:
                    found[name.asname] = name.name.split(".")[-1]
    return found


def beanie_names(tree: ast.AST) -> set[str]:
    """The names that an import of Beanie gave: `from beanie._odm import
    actions` gives `actions`, `import beanie.x as y` gives `y`. A write of
    one of them replaces a part of Beanie (BEANI-2118)."""
    found = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and (node.module or "").split(".")[0] == "beanie"
        ):
            found |= {name.asname or name.name for name in node.names}
        elif isinstance(node, ast.Import):
            found |= {
                name.asname or name.name.split(".")[0]
                for name in node.names
                if name.name.split(".")[0] == "beanie"
            }
    return found


def is_driver(
    first: ast.expr, aliases: dict[str, str], own: Set[str] = frozenset()
) -> bool:
    """The first argument names a driver class (or the bulk module): by its
    name, under an import alias, as an attribute, as dotted text (also in an
    f-string), or through `type(x)` and `x.__class__`, which reach the class
    of any object."""
    if isinstance(first, ast.Call) and ast.unparse(first.func) == "type":
        return True
    text = ast.unparse(first).removesuffix(".__dict__")
    if text.endswith(".__class__"):
        return True
    words = set(text.replace("'", ".").replace('"', ".").split("."))
    words |= {aliases[word] for word in words if word in aliases}
    if words & (DRIVER | own):
        return True
    # a target given as text: 'beanie._odm.actions.flush_stale'
    return text.lstrip("'\"").startswith("beanie.")


def patches_of_driver(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    aliases = aliases_of(tree)
    own = beanie_names(tree)
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and _called_name(node.func) in WRITES
        and node.args
        and is_driver(node.args[0], aliases, own)
    ]


def _called_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def test_no_bulk_writer_test_patches_the_driver():
    found = {
        str(path.relative_to(TESTS)): lines
        for area in AREAS
        for path in sorted((TESTS / area).rglob("*.py"))
        if (lines := patches_of_driver(path))
    }
    assert found == {}


def scan(tmp_path, source):
    sample = tmp_path / "sample.py"
    sample.write_text(source, encoding="utf-8")
    return patches_of_driver(sample)


def test_the_scan_sees_a_patch_of_a_driver_class(tmp_path):
    source = (
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr(AsyncCollection, 'bulk_write', None)\n"
    )
    assert scan(tmp_path, source) == [2]


def test_the_scan_sees_a_patch_of_the_bulk_module(tmp_path):
    source = (
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr(bulk, '_DRIVER_HAS_CLIENT_BULK_WRITE', 1)\n"
    )
    assert scan(tmp_path, source) == [2]


def test_the_scan_sees_a_patch_by_the_dotted_text(tmp_path):
    source = (
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr('pymongo.AsyncMongoClient.bulk_write', 1)\n"
    )
    assert scan(tmp_path, source) == [2]


def test_the_scan_sees_a_patch_object_of_a_driver_class(tmp_path):
    source = (
        "def test_x():\n"
        "    with mock.patch.object(pymongo.AsyncCollection, 'x'):\n"
        "        pass\n"
    )
    assert scan(tmp_path, source) == [2]


def test_the_scan_leaves_an_environment_variable_and_other_patches(tmp_path):
    source = (
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setenv('A', '1')\n"
        "    monkeypatch.setattr(config, 'x', None)\n"
    )
    assert scan(tmp_path, source) == []


def test_the_scan_sees_a_patch_of_a_beanie_module_or_class(tmp_path):
    source = (
        "from beanie._odm import actions\n"
        "from beanie import Document as D\n"
        "import beanie.bulk as bb\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr(actions, 'flush_stale', None)\n"
        "    monkeypatch.setattr(D, 'save', None)\n"
        "    monkeypatch.setattr(bb, 'x', None)\n"
        "    monkeypatch.setattr('beanie._odm.actions.flush_stale', None)\n"
    )
    assert scan(tmp_path, source) == [5, 6, 7, 8]


def test_the_scan_sees_a_patch_under_an_import_alias(tmp_path):
    source = (
        "from pymongo import AsyncCollection as C\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr(C, 'bulk_write', None)\n"
    )
    assert scan(tmp_path, source) == [3]


def test_the_scan_sees_the_builtin_setattr(tmp_path):
    source = "setattr(AsyncCollection, 'bulk_write', None)\n"
    assert scan(tmp_path, source) == [1]


def test_the_scan_sees_the_patch_functions_and_their_string_targets(tmp_path):
    source = (
        "from unittest import mock\n"
        "mock.patch('pymongo.asynchronous.collection.AsyncCollection.x')\n"
        "patch('pymongo.AsyncMongoClient.bulk_write')\n"
        "mock.patch.multiple(AsyncCollection, x=1)\n"
        "mock.patch.dict(AsyncCollection.__dict__, {})\n"
        "mock.patch(f'pymongo.{name}.AsyncCollection.x')\n"
    )
    assert scan(tmp_path, source) == [2, 3, 4, 5, 6]


def test_the_scan_sees_a_patch_of_the_class_of_an_object(tmp_path):
    source = (
        "setattr(type(collection), 'bulk_write', None)\n"
        "setattr(collection.__class__, 'bulk_write', None)\n"
    )
    assert scan(tmp_path, source) == [1, 2]
