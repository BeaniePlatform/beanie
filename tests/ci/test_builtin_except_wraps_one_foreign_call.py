"""BEANI-1081 (decision of Roman 2026-12-04, question 730 A): the Beanie
errors UsageError, StateError and NotFoundError are also ValueError/TypeError,
RuntimeError and LookupError, so an `except ValueError` around a call of
Beanie code also catches a Beanie error from deep inside and replaces its
text, and a handler cannot tell "our error" from "a bug in the code".

The rule for the Core code (`beanie/_odm`, `beanie/documents.py`, `beanie/exceptions`,
`beanie/platform/explore`, `beanie/bulk.py`): an `except` of ValueError, TypeError,
RuntimeError, LookupError or KeyError is allowed only around calls of
FOREIGN code (the language, the standard library, the driver, pydantic) and
never around an `await`. Every other handler stands in LEDGER with the reason
it was checked by hand. The ledger only shrinks: an entry whose handler is
fixed or gone fails the test until the entry is deleted."""

import ast

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"
PLACES = [
    *sorted((ROOT / "_odm").rglob("*.py")),
    *sorted((ROOT / "exceptions").rglob("*.py")),
    *sorted((ROOT / "platform" / "explore").rglob("*.py")),
    ROOT / "bulk.py",
    ROOT / "documents.py",
]
CHECKED = {
    "ValueError",
    "TypeError",
    "RuntimeError",
    "LookupError",
    "KeyError",
}

# Callees that are not Beanie code, by the name written at the call. Every
# entry is used by a handler (a test fails for an entry that is not).
FOREIGN = {
    # the language
    "int",
    "float",
    "str",
    "len",
    "list",
    "dict",
    "vars",
    "getattr",
    "setattr",
    "isinstance",
    "hash",
    "all",
    "map",
    "sorted",
    # the standard library
    "inspect.signature",
    "signature.bind",
    "json.loads",
    "json.dumps",
    "base64.b64decode",
    "ast.parse",
    "re.compile",
    "get_type_hints",
    "_current.reset",
    # the driver
    "json_util.loads",
    "IndexModel",
    # pydantic
    "TypeAdapter",
    # enums of Beanie: calling the class with a value is the enum lookup
    "UpdateResponse",
    "ViewChange",
}
# Methods of str, bytes and dict, by the name of the method, whatever holds
# the value (a name of a variable is not what makes a call foreign).
FOREIGN_METHODS = {"rsplit", "strip", "encode", "decode", "get", "pop"}

# (file, function, number of the handler in the function) -> why it stays.
# Empty since BEANI-2192: the operators and the accumulators raise Beanie
# errors, so the code reader no longer catches a TypeError of Beanie code.
LEDGER: dict[tuple[str, str, int], str] = {}


def _name(node: ast.expr) -> str:
    return ast.unparse(node)


def _is_foreign(call: ast.Call) -> bool:
    name = _name(call.func)
    if name in FOREIGN:
        return True
    if isinstance(call.func, ast.Attribute) and (
        call.func.attr in FOREIGN_METHODS
    ):
        return True
    # a call on the result of a foreign call: text.decode(), data.items()
    inner = call.func
    while isinstance(inner, ast.Attribute):
        inner = inner.value
    return isinstance(inner, ast.Call) and _is_foreign(inner)


Handler = tuple[str, str, int, ast.ExceptHandler, ast.Try]


def _checked_handlers(tree: ast.Module, file: str) -> list[Handler]:
    """The handlers of ValueError, TypeError, RuntimeError, LookupError and
    KeyError of one module, each with the function it stands in and its
    number in that function."""
    found: list[Handler] = []
    counts: dict[str, int] = {}

    def visit(node: ast.AST, scopes: list[str]) -> None:
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            scopes = [*scopes, node.name]
        if isinstance(node, ast.Try):
            for handler in node.handlers:
                kind = handler.type
                if kind is None:
                    continue
                items = kind.elts if isinstance(kind, ast.Tuple) else [kind]
                names = {_name(item).rsplit(".", 1)[-1] for item in items}
                if names & CHECKED:
                    where = ".".join(scopes) or "<module>"
                    number = counts.get(where, 0)
                    counts[where] = number + 1
                    found.append((file, where, number, handler, node))
        for child in ast.iter_child_nodes(node):
            visit(child, scopes)

    visit(tree, [])
    return found


def handlers() -> list[Handler]:
    return [
        found
        for path in PLACES
        for found in _checked_handlers(
            ast.parse(path.read_text()), path.relative_to(ROOT).as_posix()
        )
    ]


def wraps_foreign_code_only(try_node: ast.Try) -> bool:
    for statement in try_node.body:
        for node in ast.walk(statement):
            if isinstance(node, ast.Await):
                return False
            if isinstance(node, ast.Call) and not _is_foreign(node):
                return False
    return True


def offenders() -> set[tuple[str, str, int]]:
    return {
        (file, where, number)
        for file, where, number, _, try_node in handlers()
        if not wraps_foreign_code_only(try_node)
    }


def test_a_builtin_except_wraps_only_foreign_calls():
    unchecked = sorted(offenders() - set(LEDGER))
    assert not unchecked, (
        "an except of ValueError, TypeError, RuntimeError, LookupError or "
        "KeyError wraps a call of Beanie code or an await: wrap one foreign "
        "call and translate the error at once, or check the handler and put "
        f"it in LEDGER with the reason: {unchecked}"
    )


def test_the_ledger_has_no_entry_that_is_fixed_or_gone():
    stale = sorted(set(LEDGER) - offenders())
    assert not stale, f"delete these entries of LEDGER: {stale}"


def _verdicts(source: str) -> list[bool]:
    return [
        wraps_foreign_code_only(try_node)
        for _, _, _, _, try_node in _checked_handlers(
            ast.parse(source), "snippet.py"
        )
    ]


def test_the_scan_refuses_an_await_in_the_try_body():
    assert _verdicts(
        "async def f():\n    try:\n        await run_query()\n"
        "    except ValueError:\n        pass\n"
    ) == [False]


def test_the_scan_refuses_a_call_of_beanie_code_in_the_try_body():
    assert _verdicts(
        "def f(self):\n    try:\n        self.run()\n"
        "    except TypeError:\n        pass\n"
    ) == [False]


def test_the_scan_accepts_one_foreign_call():
    assert _verdicts(
        "def f(text):\n    try:\n        return int(text)\n"
        "    except ValueError:\n        raise Err('x')\n"
    ) == [True]


def test_the_scan_ignores_handlers_of_other_classes():
    assert (
        _verdicts(
            "def f():\n    try:\n        run()\n"
            "    except OSError:\n        pass\n"
        )
        == []
    )


def test_every_foreign_name_is_used_by_a_handler():
    used = {
        _name(call.func)
        for _, _, _, _, try_node in handlers()
        for statement in try_node.body
        for call in ast.walk(statement)
        if isinstance(call, ast.Call)
    }
    methods = {name.rsplit(".", 1)[-1] for name in used if "." in name} | {
        call.func.attr
        for _, _, _, _, try_node in handlers()
        for statement in try_node.body
        for call in ast.walk(statement)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
    }
    assert not FOREIGN - used, f"unused: {sorted(FOREIGN - used)}"
    assert not FOREIGN_METHODS - methods, (
        f"unused: {sorted(FOREIGN_METHODS - methods)}"
    )
