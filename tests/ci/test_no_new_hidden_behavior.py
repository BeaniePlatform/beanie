"""BEANI-744 (the rule "no implicit or dynamic behavior", Roman 2026-11-26): an
AST scan of the package for the mechanisms that the audit lists, so a new one
cannot come in unseen. Every mechanism that exists must be on the list
`tests/ci/implicit_behavior_allowed.json` (decisions 692-701, 893 A); the list
only shrinks: a new entry is a decision of Roman, and a mechanism that is
gone must leave the list.

Mechanisms: a metaclass, `__init_subclass__`, `__set_name__`,
`__class_getitem__`, a module or class `__getattr__`, `ContextVar`, `os.environ`
and `os.getenv`, `importlib.import_module` and `__import__`, `setattr()`,
`object.__setattr__`, `exec` and `eval`, and `type(name, bases, dict)`.
An entry is a file, a kind and the name of the class where one applies; the
count of uses in the file is part of the entry."""

import ast
import collections
import json
from pathlib import Path

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"
ALLOWED_FILE = Path(__file__).parent / "implicit_behavior_allowed.json"

CLASS_HOOKS = ("__init_subclass__", "__set_name__", "__class_getitem__")


def _call_names(node: ast.Call) -> tuple[str | None, str | None]:
    func = node.func
    if isinstance(func, ast.Attribute):
        base = func.value.id if isinstance(func.value, ast.Name) else None
        return func.attr, base
    if isinstance(func, ast.Name):
        return func.id, None
    return None, None


def _found_in(tree: ast.AST) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            found += [
                ("metaclass", node.name)
                for keyword in node.keywords
                if keyword.arg == "metaclass"
            ]
            found += [
                (item.name, node.name)
                for item in node.body
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
                and item.name in CLASS_HOOKS
            ]
        elif isinstance(node, ast.FunctionDef) and node.name == "__getattr__":
            found.append(("__getattr__", ""))
        elif isinstance(node, ast.Call):
            name, base = _call_names(node)
            if name == "ContextVar":
                found.append(("ContextVar", ""))
            elif name == "getenv" and base in ("os", None):
                found.append(("os.getenv", ""))
            elif name in ("import_module", "__import__"):
                found.append((name, ""))
            elif name == "setattr" and base is None:
                found.append(("setattr()", ""))
            elif name == "__setattr__" and base == "object":
                found.append(("object.__setattr__", ""))
            elif name in ("exec", "eval") and base is None:
                found.append((name, ""))
            elif name == "type" and base is None and len(node.args) == 3:
                found.append(("type(name, bases, dict)", ""))
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            found += [
                (f"os.{alias.name}", "")
                for alias in node.names
                if alias.name in ("environ", "getenv")
            ]
        elif (
            isinstance(node, ast.Attribute)
            and node.attr == "environ"
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"
        ):
            found.append(("os.environ", ""))
    return found


def scan() -> dict[tuple[str, str, str], int]:
    counts: collections.Counter[tuple[str, str, str]] = collections.Counter()
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT.parent).as_posix()
        tree = ast.parse(path.read_text("utf-8"))
        for kind, name in _found_in(tree):
            counts[relative, kind, name] += 1
    return dict(counts)


def allowed() -> dict[tuple[str, str, str], int]:
    rows = json.loads(ALLOWED_FILE.read_text("utf-8"))["entries"]
    return {
        (row["file"], row["kind"], row["name"]): row["count"] for row in rows
    }


def test_no_mechanism_is_new():
    """A mechanism that is not on the list is a rule violation until Roman
    says yes (then it gets a row with its decision)."""
    known = allowed()
    new = sorted(
        f"{file} {kind} {name} x{count}"
        for (file, kind, name), count in scan().items()
        if count > known.get((file, kind, name), 0)
    )
    assert new == []


def test_the_list_only_shrinks():
    """A mechanism that was reworked leaves the list in the same change."""
    seen = scan()
    stale = sorted(
        f"{file} {kind} {name}"
        for (file, kind, name), count in allowed().items()
        if seen.get((file, kind, name), 0) < count
    )
    assert stale == []


def test_every_entry_names_its_decision_or_says_it_is_not_classified():
    rows = json.loads(ALLOWED_FILE.read_text("utf-8"))["entries"]
    assert rows
    for row in rows:
        assert row["decision"], row


def test_the_scan_sees_every_mechanism_it_lists():
    """A scan that misses a kind would let it in unseen: one snippet with each."""
    source = (
        "import os, importlib\n"
        "from contextvars import ContextVar\n"
        "class A(metaclass=M):\n"
        "    def __init_subclass__(cls): ...\n"
        "    def __set_name__(self, owner, name): ...\n"
        "    def __class_getitem__(cls, item): ...\n"
        "def __getattr__(name): ...\n"
        "V = ContextVar('v')\n"
        "os.getenv('X'); os.environ['Y']\n"
        "importlib.import_module('m'); __import__('m')\n"
        "setattr(a, 'b', 1); object.__setattr__(a, 'b', 1)\n"
        "exec('1'); eval('1'); type('T', (), {})\n"
    )
    assert {k for k, _ in _found_in(ast.parse("from os import environ"))} == {
        "os.environ"
    }
    assert {k for k, _ in _found_in(ast.parse("getenv('X')"))} == {"os.getenv"}
    kinds = {kind for kind, _ in _found_in(ast.parse(source))}
    assert kinds == {
        "metaclass",
        "__init_subclass__",
        "__set_name__",
        "__class_getitem__",
        "__getattr__",
        "ContextVar",
        "os.getenv",
        "os.environ",
        "import_module",
        "__import__",
        "setattr()",
        "object.__setattr__",
        "exec",
        "eval",
        "type(name, bases, dict)",
    }
