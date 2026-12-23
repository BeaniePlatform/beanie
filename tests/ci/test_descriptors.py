"""BEANI-1880, decision 63 A (widened by 68 A): the only descriptor in the
package `beanie/` is the one that serves the four name groups of a Document
(`beanie_state`, `beanie_model`, `beanie_links`, `beanie_family`). No other
class defines `__get__`, `__set__` or `__delete__`, so no hidden descriptor
can change what a class of the user returns. One more place is allowed for now
(BEANI-1561; approved by Roman 2026-12-06, row 845 A, only in Beanie's own
enums): `OldMember` in an enum of Beanie itself, which warns
for the lower case name of Beanie 2 (`MergeStrategy.local`) and answers with
the new member; it is never put on a class of the user and an enum cannot
warn on a name without a descriptor or a metaclass."""

import ast

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"
PROTOCOL = frozenset({"__get__", "__set__", "__delete__", "__set_name__"})

# (file under beanie/, class): why it may define the descriptor protocol
ALLOWED = {
    ("_odm/namespaces.py", "NameGroup"): "the four name groups of a Document",
    ("_deprecation.py", "OldMember"): (
        "approved by Roman 2026-12-06, row 845 A (decision 63 A, 68 A): the old "
        "lower case name of a member of an enum of Beanie (BEANI-1561); "
        "warns and gives the new member; no metaclass"
    ),
}


def descriptors(source: str) -> list[tuple[str, int, str]]:
    """(class, line, method) of each descriptor method in `source`."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ClassDef):
            continue
        for item in node.body:
            if (
                isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
                and item.name in PROTOCOL
            ):
                found.append((node.name, item.lineno, item.name))
    return found


def test_the_scan_finds_a_descriptor():
    source = (
        "class A:\n    def __get__(self, i, o): ...\nclass B:\n    x = 1\n"
    )
    assert descriptors(source) == [("A", 2, "__get__")]


def test_only_the_name_group_is_a_descriptor():
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        for name, line, method in descriptors(path.read_text(encoding="utf8")):
            if (relative, name) not in ALLOWED:
                found.append(f"{relative}:{line} {name}.{method}")
    assert found == []


def test_every_allowed_descriptor_still_exists():
    for relative, name in ALLOWED:
        source = (ROOT / relative).read_text(encoding="utf8")
        assert any(found == name for found, _, _ in descriptors(source))
