"""BEANI-1905 (decision 90 A of Roman, item 5): no `getattr`, `hasattr`,
`setattr` or `delattr` by a private name ("_name") in the package. Optional
behavior is a public member of an explicit Protocol or base class with a
default, not a hidden lookup: "if such a hidden method is needed, make it
public; looking for it with getattr is an obscure Python feature" (Roman).

The list of exceptions only shrinks (what is left is a private field of a
foreign object: docker-py, asyncio, pymongo, and one flag of our own that
must not be inherited): an entry that no longer matches a call
fails the test, so it is removed when the place is fixed. A new place is
refused.
Mutation: add `getattr(x, "_hidden", None)` to any module of beanie and the
first test turns red."""

import ast
from collections import Counter

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"
BUILTINS = {"getattr", "hasattr", "setattr", "delattr"}

# (module path under beanie/, the private name) -> why it is still here and
# which step removes it. Only ever removed from.
EXCEPTIONS: dict[tuple[str, str], str] = {
    (
        "notebook/_container/engine.py",
        "_response",
    ): "docker-py hangs the HTTP "
    "response of an attach on the socket as `_response`; read to close the "
    "stream, and a client without it only loses that close",
    (
        "notebook/_container/engine.py",
        "_sock",
    ): "the SocketIO of the standard "
    "library (made by `makefile`) keeps the real socket in `_sock`; "
    "`sendall` needs it, `write()` of the wrapper may send a part",
    (
        "platform/admin/_notebooks.py",
        "_transport",
    ): "asyncio has no public way to "
    "close the transport of a subprocess; `Process._transport` is read with "
    "a default (a Python that renames it only loses this close)",
    ("exceptions/_driver.py", "_message"): "the text field of a "
    "pymongo error (a foreign object: the copy of a wrapped driver error "
    "must replace it, and the check and the write are two calls)",
}


# how many calls each exception covers: a second call of the same name in a
# module is a new place and needs a new count (and a reason)
COUNTS: dict[tuple[str, str], int] = {
    **dict.fromkeys(EXCEPTIONS, 1),
    ("exceptions/_driver.py", "_message"): 2,
}


def _private(node: ast.AST) -> str | None:
    """The private name a node spells: a string constant "_x", or an f-string
    that starts with "_" (written as f"_..."), else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        name = node.value
    elif (
        isinstance(node, ast.JoinedStr)
        and node.values
        and isinstance(node.values[0], ast.Constant)
        and isinstance(node.values[0].value, str)
    ):
        name = "f" + node.values[0].value + "{...}"
        return name if node.values[0].value.startswith("_") else None
    else:
        return None
    if name.startswith("_") and not name.startswith("__"):
        return name
    return None


def _is_dict_of_an_object(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "__dict__"


def found_in(source: str) -> Counter[str]:
    """Every place of one module that looks up a private name by a string,
    one count per call: getattr and friends, and a poke into `obj.__dict__`
    (`[..]`, `.get(..)`, `.pop(..)`, `in`)."""
    places: Counter[str] = Counter()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        name: str | None = None
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in BUILTINS
            and len(node.args) >= 2
        ):
            name = _private(node.args[1])
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"get", "pop", "setdefault"}
            and _is_dict_of_an_object(node.func.value)
            and node.args
        ):
            name = _private(node.args[0])
        elif isinstance(node, ast.Subscript) and _is_dict_of_an_object(
            node.value
        ):
            name = _private(node.slice)
        elif (
            isinstance(node, ast.Compare)
            and len(node.ops) == 1
            and isinstance(node.ops[0], ast.In | ast.NotIn)
            and _is_dict_of_an_object(node.comparators[0])
        ):
            name = _private(node.left)
        if name is not None:
            places[name] += 1
    return places


def found() -> Counter[tuple[str, str]]:
    places: Counter[tuple[str, str]] = Counter()
    for path in sorted(ROOT.rglob("*.py")):
        module = path.relative_to(ROOT).as_posix()
        for name, count in found_in(path.read_text(encoding="utf-8")).items():
            places[module, name] += count
    return places


def test_no_new_lookup_by_a_private_name():
    seen = found()
    new = sorted(
        place for place, count in seen.items() if count > COUNTS.get(place, 0)
    )
    assert not new, (
        "getattr/hasattr/setattr/delattr by a private name: make the member "
        f"public on an explicit Protocol or base class instead: {new}"
    )


def test_an_exception_that_no_longer_matches_is_removed():
    seen = found()
    gone = sorted(
        place for place, count in COUNTS.items() if seen[place] < count
    )
    assert not gone, f"remove these from EXCEPTIONS (fixed): {gone}"


def test_the_rule_sees_every_form():
    source = """
getattr(x, "_a")
hasattr(x, "_b")
setattr(x, "_c", 1)
delattr(x, "_d")
getattr(x, f"_{kind}")
x.__dict__["_e"]
x.__dict__.get("_f")
x.__dict__.pop("_g", None)
"_h" in x.__dict__
getattr(x, "_a")
"""
    seen = found_in(source)
    assert seen == Counter(
        {
            "_a": 2,
            "_b": 1,
            "_c": 1,
            "_d": 1,
            "f_{...}": 1,
            "_e": 1,
            "_f": 1,
            "_g": 1,
            "_h": 1,
        }
    )


def test_the_rule_ignores_public_dunder_and_dynamic_names():
    source = """
getattr(x, "name")
getattr(x, "__class__")
getattr(x, name)
getattr(x, f"{kind}_")
x.__dict__["name"]
"_h" in other
"""
    assert not found_in(source)
