"""BEANI-1971: no test replaces the server version by a monkeypatch. The rule
is that `monkeypatch` is for environment variables only. A test that needs a
class on another server version sets the state in a child process that
runs the code under test, or uses a real server of that version.

The scan finds a write (setattr, delattr, setitem, delitem, patch.object) of
the binding module however it is spelled: by its name, under another name
(`from beanie._odm import binding as b`), as an attribute chain
(`beanie._odm.binding`, `_odm.binding`), its `__dict__`, or the dotted text
("beanie._odm.binding.x")."""

import ast
from pathlib import Path

from tests.support.process import REPOSITORY

TESTS = REPOSITORY / "tests"
MODULE = "beanie._odm.binding"


def names_of_the_module(tree: ast.AST) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "beanie._odm":
            names |= {
                a.asname or a.name for a in node.names if a.name == "binding"
            }
        elif isinstance(node, ast.Import):
            names |= {
                a.asname for a in node.names if a.name == MODULE and a.asname
            }
    return names | {"binding"}


WRITES = {"setattr", "delattr", "setitem", "delitem", "object"}


def is_the_module(first: ast.expr, names: set[str]) -> bool:
    """The first argument is the module, the module dict, or the dotted
    text of the module, however the module was imported."""
    if isinstance(first, ast.Constant):
        return isinstance(first.value, str) and first.value.startswith(MODULE)
    text = ast.unparse(first).removesuffix(".__dict__")
    return text in names or text == MODULE or text.endswith("_odm.binding")


def patches_of_binding(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = names_of_the_module(tree)
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in WRITES
        and node.args
        and is_the_module(node.args[0], names)
    ]


def test_no_test_patches_the_binding_module():
    found = {
        str(path.relative_to(TESTS)): lines
        for path in sorted(TESTS.rglob("*.py"))
        if (lines := patches_of_binding(path))
    }
    assert found == {}


def scan(tmp_path, source):
    sample = tmp_path / "sample.py"
    sample.write_text(source, encoding="utf-8")
    return patches_of_binding(sample)


def test_the_scan_sees_a_patch_by_the_name_binding(tmp_path):
    source = (
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr(binding, 'database_major_version', 1)\n"
    )
    assert scan(tmp_path, source) == [2]


def test_the_scan_sees_a_patch_by_another_name_of_the_module(tmp_path):
    source = (
        "from beanie._odm import binding as b\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr(b, 'database_major_version', 1)\n"
    )
    assert scan(tmp_path, source) == [3]


def test_the_scan_sees_a_patch_by_the_dotted_text(tmp_path):
    source = (
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr('beanie._odm.binding.bound', None)\n"
    )
    assert scan(tmp_path, source) == [2]


def test_the_scan_leaves_the_patch_of_something_else(tmp_path):
    source = (
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr(other, 'x', 1)\n"
        "    monkeypatch.setattr('beanie.auth._passwords.N', 1)\n"
    )
    assert scan(tmp_path, source) == []


def test_the_scan_sees_a_patch_by_the_attribute_chain_of_the_import(tmp_path):
    source = (
        "import beanie._odm.binding\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr(beanie._odm.binding, 'x', 1)\n"
    )
    assert scan(tmp_path, source) == [3]


def test_the_scan_sees_a_patch_by_the_package_and_the_attribute(tmp_path):
    source = (
        "from beanie import _odm\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr(_odm.binding, 'x', 1)\n"
    )
    assert scan(tmp_path, source) == [3]


def test_the_scan_sees_a_delattr_of_the_module(tmp_path):
    source = (
        "def test_x(monkeypatch):\n    monkeypatch.delattr(binding, 'x')\n"
    )
    assert scan(tmp_path, source) == [2]


def test_the_scan_sees_a_patch_object_of_the_module(tmp_path):
    source = (
        "from unittest import mock\n"
        "def test_x():\n"
        "    with mock.patch.object(binding, 'x'):\n"
        "        pass\n"
    )
    assert scan(tmp_path, source) == [3]


def test_the_scan_sees_a_setitem_of_the_module_dict(tmp_path):
    source = (
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setitem(binding.__dict__, 'x', 1)\n"
    )
    assert scan(tmp_path, source) == [2]
