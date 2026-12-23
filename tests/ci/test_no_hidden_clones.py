"""BEANI-764: an object is not made by skipping its `__init__`
(`object.__new__(cls)`, `cls.__new__(cls)`) and filled by
`__dict__.update(...)`. That is implicit Python machinery (item 8 of the rule
of implicit behavior): the reader cannot see which fields an object has. A
class makes its copy in visible code, with its constructor or by plain
assignment of named attributes.

The few places that must build an object without a constructor are listed
here by file and function, each with its reason. The list only shrinks."""

import ast

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"
PLACES = sorted((ROOT / "_odm").rglob("*.py"))

# (path under beanie/, function) -> why
ALLOWED = {
    (
        "_odm/queries/chain.py",
        "_evolve",
    ): "the one place where a query is made from another query (many classes, "
    "their constructors differ); it assigns the named attributes",
    (
        "_odm/fields/sensitive_value.py",
        "_make",
    ): "a slotted value class that refuses __init__ for a wrapped value",
    (
        "exceptions/_driver.py",
        "_copy_into",
    ): "pickling: the constructors of the driver errors have different "
    "signatures",
}


def hidden_clones(source: str) -> list[tuple[str, int]]:
    """(function name, line) of every `X.__new__(...)` call and every
    `X.__dict__.update(...)` call."""
    found: list[tuple[str, int]] = []

    def visit(node: ast.AST, function: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = (
                child.name
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
                else function
            )
            if isinstance(child, ast.Call) and isinstance(
                child.func, ast.Attribute
            ):
                func = child.func
                is_new = func.attr == "__new__"
                is_dict_update = (
                    func.attr == "update"
                    and isinstance(func.value, ast.Attribute)
                    and func.value.attr == "__dict__"
                )
                if is_new or is_dict_update:
                    found.append((function, child.lineno))
            visit(child, name)

    visit(ast.parse(source), "")
    return found


def test_no_object_is_made_by_skipping_its_init():
    found = [
        f"{path.relative_to(ROOT)}:{line} ({function})"
        for path in PLACES
        for function, line in hidden_clones(path.read_text(encoding="utf8"))
        if (str(path.relative_to(ROOT)), function) not in ALLOWED
    ]
    assert found == []


def test_every_allowed_place_still_exists():
    for (name, function), _ in ALLOWED.items():
        source = (ROOT / name).read_text(encoding="utf8")
        assert any(f == function for f, _ in hidden_clones(source)), (
            name,
            function,
        )


def test_the_scan_sees_both_forms():
    source = (
        "def a(c):\n    return object.__new__(c)\n"
        "def b(x, y):\n    x.__dict__.update(y)\n"
    )
    assert hidden_clones(source) == [("a", 2), ("b", 4)]


def test_the_scan_has_files_to_read():
    assert len(PLACES) > 100
