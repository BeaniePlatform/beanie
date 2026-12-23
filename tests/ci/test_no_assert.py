"""BEANI-1585: no code of beanie/ and of the notebook package has an `assert`
as a check of state. An `assert` vanishes under `python -O` and otherwise
raises `AssertionError`, which is no `BeanieError`. A state a user can reach
raises a Beanie error with a hint; a narrowing for the type checker is
written so that no assert is needed."""

import ast

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"
PLACES = sorted(ROOT.rglob("*.py"))
# File names that may keep an assert (none now). It only shrinks.
ALLOWED: set[str] = set()


def asserts(source: str) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Assert)
    ]


def test_no_assert_in_the_code():
    found = [
        f"{path}:{line}"
        for path in PLACES
        for line in asserts(path.read_text(encoding="utf8"))
        if path.name not in ALLOWED
    ]
    assert found == []


def test_the_scan_sees_an_assert():
    assert asserts("def f(x):\n    assert x is not None\n") == [2]


def test_the_scan_has_files_to_read():
    assert any(p.name == "_toolbox.py" for p in PLACES)
    assert any(p.name == "supervisor.py" for p in PLACES)
    assert len(PLACES) > 300
