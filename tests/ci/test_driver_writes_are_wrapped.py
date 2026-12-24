"""BEANI-2026 slice 4: every write of a document that reaches the driver
inside `beanie/_odm` has its driver errors translated into one place. A write
call (`insert_one`, `update_many`, `bulk_write` ...) on a collection or a
client is allowed when it stands

- inside the argument of `invalidating(...)` (it catches the driver errors
  of the call and wraps them with `reraise`), or
- in a function decorated with `wrap_driver_errors`, or
- in a `try` whose handler names `DRIVER_CALL_ERRORS` (or `BaseException`)
  and calls `reraise(...)` or the `_fail(...)` of the bulk writer, or
- in the function listed in LEDGER with the reason (checked by hand).

The ledger only shrinks: an entry whose call is wrapped or gone fails the
test until the entry is deleted."""

import ast
from typing import TypeGuard

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"
PLACES = sorted((ROOT / "_odm").rglob("*.py"))
WRITES = {
    "insert_one",
    "insert_many",
    "replace_one",
    "update_one",
    "update_many",
    "delete_one",
    "delete_many",
    "find_one_and_update",
    "find_one_and_replace",
    "find_one_and_delete",
    "bulk_write",
}
# A call of these names is a driver call, whatever the receiver is called,
# except on a Beanie query: `query.replace_one(...)` and the update of
# `cls.find_all(...)` are methods of Beanie, not of the driver. So is the row
# gateway (BEANI-2034): its own driver calls are inside `invalidating(...)`.
BEANIE_RECEIVERS = ("query", "cls.find_all(", "RowGateway(")
WRAPPING_CALLS = {"invalidating", "_invalidating"}
WRAPPING_DECORATORS = {"wrap_driver_errors"}
HANDLED = {"DRIVER_CALL_ERRORS", "BaseException"}
TRANSLATORS = {"reraise", "_fail"}

# The one call of the gateway on itself: `self.insert_one(...)` inside
# `RowGateway` is its own method, whose driver call the scan checks where it
# stands. No other receiver and no other class gets this.
GATEWAY_CLASS = "RowGateway"
GATEWAY_OWN_CALL = "self.insert_one"

# (file, function) -> why the call is safe. Empty means every call is wrapped.
LEDGER: dict[tuple[str, str], str] = {}


def _text(node: ast.AST) -> str:
    return ast.unparse(node)


def _is_driver_write(node: ast.AST) -> TypeGuard[ast.Call]:
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in WRITES
    ):
        return False
    return not _text(node.func.value).startswith(BEANIE_RECEIVERS)


def _is_gateway_own_call(node: ast.Call, scopes: list[str]) -> bool:
    return (
        scopes[:1] == [GATEWAY_CLASS] and _text(node.func) == GATEWAY_OWN_CALL
    )


def _translates(handler: ast.ExceptHandler) -> bool:
    """The handler hands the error to the translator: `reraise(error)` or
    the `_fail(...)` of the bulk writer (it raises the wrapped class)."""
    return any(
        isinstance(node, ast.Call)
        and _text(node.func).rsplit(".", 1)[-1] in TRANSLATORS
        for statement in handler.body
        for node in ast.walk(statement)
    )


def _handles_driver_errors(node: ast.Try) -> bool:
    for handler in node.handlers:
        kind = handler.type
        if kind is None:
            continue
        items = kind.elts if isinstance(kind, ast.Tuple) else [kind]
        names = {_text(item).rsplit(".", 1)[-1] for item in items}
        if names & HANDLED and _translates(handler):
            return True
    return False


def _unwrapped(source: str) -> list[tuple[str, int]]:
    """(function, line) of every driver write of `source` that nothing
    wraps."""
    tree = ast.parse(source)
    found: list[tuple[str, int]] = []

    def visit(node: ast.AST, scopes: list[str], wrapped: bool) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scopes = [*scopes, node.name]
            wrapped = wrapped or any(
                _text(decorator).rsplit(".", 1)[-1] in WRAPPING_DECORATORS
                for decorator in node.decorator_list
            )
        if isinstance(node, ast.ClassDef):
            scopes = [*scopes, node.name]
        if isinstance(node, ast.Call):
            if _text(node.func).rsplit(".", 1)[-1] in WRAPPING_CALLS:
                for child in ast.iter_child_nodes(node):
                    visit(child, scopes, True)
                return
        if isinstance(node, ast.Try) and _handles_driver_errors(node):
            for child in node.body:
                visit(child, scopes, True)
            for child in [*node.handlers, *node.orelse, *node.finalbody]:
                visit(child, scopes, wrapped)
            return
        if (
            _is_driver_write(node)
            and not wrapped
            and not _is_gateway_own_call(node, scopes)
        ):
            found.append((".".join(scopes) or "<module>", node.lineno))
        for child in ast.iter_child_nodes(node):
            visit(child, scopes, wrapped)

    visit(tree, [], False)
    return found


def unwrapped_writes() -> set[tuple[str, str]]:
    return {
        (path.relative_to(ROOT).as_posix(), function)
        for path in PLACES
        for function, _ in _unwrapped(path.read_text())
    }


def test_every_driver_write_of_a_document_is_wrapped():
    unchecked = sorted(unwrapped_writes() - set(LEDGER))
    assert not unchecked, (
        "a write call to the driver is not inside invalidating(...), a "
        "function with @wrap_driver_errors or a try that handles "
        "DRIVER_CALL_ERRORS: wrap it, or check it and put the function in "
        f"LEDGER with the reason: {unchecked}"
    )


def test_the_ledger_has_no_entry_that_is_wrapped_or_gone():
    stale = sorted(set(LEDGER) - unwrapped_writes())
    assert not stale, f"delete these entries of LEDGER: {stale}"


def test_the_scan_refuses_a_bare_write():
    assert _unwrapped(
        "async def f(collection):\n    await collection.insert_one({})\n"
    ) == [("f", 2)]


def test_the_scan_accepts_a_write_inside_invalidating():
    assert (
        _unwrapped(
            "async def f(self, collection):\n"
            "    await self.invalidating(collection.update_one({}, {}))\n"
        )
        == []
    )


def test_the_scan_accepts_a_wrapped_function_and_a_handling_try():
    assert (
        _unwrapped(
            "@wrap_driver_errors\nasync def f(collection):\n"
            "    await collection.delete_one({})\n"
        )
        == []
    )
    assert (
        _unwrapped(
            "async def f(client):\n    try:\n"
            "        await client.bulk_write([])\n"
            "    except DRIVER_CALL_ERRORS as error:\n        reraise(error)\n"
        )
        == []
    )


def test_the_scan_ignores_a_beanie_query_method_of_the_same_name():
    assert (
        _unwrapped("async def f(query):\n    await query.replace_one({})\n")
        == []
    )


def test_the_scan_refuses_a_handler_that_does_not_translate():
    assert _unwrapped(
        "async def f(client):\n    try:\n"
        "        await client.bulk_write([])\n"
        "    except DRIVER_CALL_ERRORS:\n        pass\n"
    ) == [("f", 3)]


def test_the_scan_finds_a_driver_write_on_any_receiver_name():
    assert _unwrapped("async def f(c):\n    await c.insert_many([])\n") == [
        ("f", 2)
    ]


def test_the_scan_accepts_the_gateway_calling_its_own_insert_one():
    assert (
        _unwrapped(
            "class RowGateway:\n    async def f(self):\n"
            "        await self.insert_one({})\n"
        )
        == []
    )


def test_the_scan_still_refuses_a_raw_write_near_the_gateway():
    for name, call in (
        ("RowGateway", "self._collection().insert_one({})"),
        ("RowGateway", "self.collection.insert_one({})"),
        ("RowGateway", "self.update_one({}, {})"),
        ("Other", "self.insert_one({})"),
    ):
        source = (
            f"class {name}:\n    async def f(self):\n        await {call}\n"
        )
        assert _unwrapped(source) == [(f"{name}.f", 3)]
