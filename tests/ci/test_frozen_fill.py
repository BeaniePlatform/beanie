"""BEANI-772, decision 893 A: item 8 of the rule of implicit behavior.

A frozen object may be filled while it is being built (sorting and
de-duplicating the value it was built with, in `__post_init__`); it must never
be changed afterwards. `object.__setattr__` is how Python allows the first, so
it is allowed in exactly one helper, listed here by file and function:
`_set` of `beanie/platform/introspection/_ir.py`. The list has one entry and does not
grow without a decision of Roman.

This test only watches the introspection package, where the frozen IR lives;
the other uses of `object.__setattr__` in `beanie/` are not under this rule
(they are listed by the audit of BEANI-744)."""

import ast

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"
WATCHED = sorted((ROOT / "platform" / "introspection").rglob("*.py"))

# (path under beanie/, function) -> why
EXCEPTIONS = {
    (
        "platform/introspection/_ir.py",
        "_set",
    ): "fills a frozen dataclass during its own construction (canonical "
    "order, no duplicates); never called after construction",
}


def _is_object(node: ast.AST) -> bool:
    """`object` or `builtins.object`."""
    if isinstance(node, ast.Name):
        return node.id == "object"
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "object"
        and isinstance(node.value, ast.Name)
        and node.value.id == "builtins"
    )


def object_setattr_calls(source: str) -> list[tuple[str, int]]:
    """(function name, line) of every use of `object.__setattr__`, called or
    not (so `s = object.__setattr__` is found too). The test restricts where
    it may appear; that it is used only during construction is the review's
    job."""
    found: list[tuple[str, int]] = []

    def visit(node: ast.AST, function: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = (
                child.name
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
                else function
            )
            if (
                isinstance(child, ast.Attribute)
                and child.attr == "__setattr__"
                and _is_object(child.value)
            ):
                found.append((function, child.lineno))
            visit(child, name)

    visit(ast.parse(source), "")
    return found


def test_the_exception_list_has_exactly_one_entry():
    assert list(EXCEPTIONS) == [("platform/introspection/_ir.py", "_set")]


def test_object_setattr_is_used_only_where_the_exception_is_named():
    found = [
        f"{path.relative_to(ROOT)}:{line} ({function})"
        for path in WATCHED
        for function, line in object_setattr_calls(
            path.read_text(encoding="utf8")
        )
        if (str(path.relative_to(ROOT)), function) not in EXCEPTIONS
    ]
    assert found == []


def test_the_named_exception_still_exists_once_at_module_level():
    assert WATCHED
    for name, function in EXCEPTIONS:
        assert ROOT / name in WATCHED
        source = (ROOT / name).read_text(encoding="utf8")
        assert [f for f, _ in object_setattr_calls(source)] == [function]
        top = [
            node.name
            for node in ast.parse(source).body
            if isinstance(node, ast.FunctionDef)
        ]
        assert top.count(function) == 1


def test_the_scan_sees_a_call_in_another_function():
    source = "def other(x):\n    object.__setattr__(x, 'a', 1)\n"
    assert object_setattr_calls(source) == [("other", 2)]


def test_the_scan_sees_every_form():
    for source, where in (
        (
            "class A:\n    def m(self):\n        object.__setattr__(self, 'a', 1)\n",
            "m",
        ),
        (
            "def f():\n    def g(x):\n        object.__setattr__(x, 'a', 1)\n",
            "g",
        ),
        ("async def h(x):\n    object.__setattr__(x, 'a', 1)\n", "h"),
        ("object.__setattr__(1, 'a', 1)\n", ""),
        ("def k():\n    s = object.__setattr__\n", "k"),
        (
            "import builtins\ndef k(x):\n    builtins.object.__setattr__(x, 'a', 1)\n",
            "k",
        ),
    ):
        assert [f for f, _ in object_setattr_calls(source)] == [where], source
