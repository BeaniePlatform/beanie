"""BEANI-1581: a broad `except` in Beanie's code either re-raises, or keeps
the error to raise it later (`errors.append(...)`), or logs it. An error of
Beanie's own code never disappears without a trace. The Core code was scanned
first (`beanie/_odm`, `beanie/exceptions`, `beanie/platform/explore`, `beanie/bulk.py`);
the scan now covers every file of `beanie/`. A handler that is meant to stay
quiet is listed in KEPT with the reason, and the list only shrinks."""

import ast

from tests.support.process import REPOSITORY

ROOT = REPOSITORY / "beanie"
PLACES = sorted(ROOT.rglob("*.py"))
BROAD = {"Exception", "BaseException"}
LOG_CALLS = {"exception", "error", "warning", "critical", "info", "debug"}


# A handler that keeps the error in a way the scan does not see, by place
# (file, function, which broad handler of the function, counted from 0). Each
# one is checked by hand and the list only shrinks.
KEPT = {
    # `self._fail(...)` raises the error after the outcome is settled
    ("_odm/bulk.py", "_send_in_one_request", 0),
    # the first stop (a cancellation) is kept and raised after the loop
    ("_odm/bulk.py", "_do_after_work", 1),
    # BEANI-2098: the failure of the cache backend is returned as a
    # CacheBackendError (cause kept); the caller raises it, or notes it on
    # the error of the write and logs it, so it never disappears
    ("_odm/cache.py", "_invalidate_scope", 0),
    # the failure is the answer: the person who asked sees it as text, or the
    # value of a probe is "unknown" and the caller asks the human
    ("platform/admin/_assistant.py", "is_critical", 0),
    ("platform/admin/_assistant.py", "_first_match", 0),
    ("platform/admin/_assistant.py", "dry_run", 0),
    (
        "platform/admin/_security.py",
        "identify",
        0,
    ),  # a bad cookie is no identity
    ("platform/admin/_sessions.py", "session_secret", 0),  # same
    (
        "platform/admin/_shell.py",
        "source_of",
        0,
    ),  # an unknown name is not linked
    ("notebook/_container/engine.py", "_pump", 0),  # the end of the pipe
    # folded notebook kernel (BEANI-2342): the failure is returned as text
    ("notebook/_kernel/cell.py", "run_cell", 0),  # the error of the cell
    ("notebook/_kernel/supervisor.py", "_prctl", 0),  # returned to caller
    ("notebook/_kernel/values.py", "_row", 0),  # shown with repr instead
    ("notebook/_kernel/values.py", "rows_of", 0),  # shown as text instead
    ("notebook/_kernel/values.py", "outputs_for", 0),  # a broken __repr__
    ("notebook/_kernel/worker.py", "prepare_models", 0),  # returned as error
    # the cache failure is logged by `failed()` (once as a warning)
    ("cache/_safe.py", "get", 0),
    ("cache/_safe.py", "set", 0),
    ("cache/_versioned.py", "get", 0),
    ("cache/_versioned.py", "read", 0),
    # the command answers the operator with a text and an exit code
    ("executors/_notebook_image.py", "check_command", 0),
    ("executors/_notebook_image.py", "run_in_image", 0),
    ("executors/_notebook_image.py", "_run_once", 1),
    ("executors/_notebook_runner.py", "check", 0),
    ("executors/_notebook_runner.py", "check", 1),
    # the error is the value: kept in the schema of the collection
    ("platform/introspection/_inspector.py", "inspect_database", 0),
    ("platform/introspection/_inspector.py", "one", 0),
    # optional metadata that views and some deployments do not give
    ("platform/introspection/_sampler.py", "_estimate", 0),
}


def is_broad(handler: ast.ExceptHandler) -> bool:
    kind = handler.type
    if kind is None:
        return True
    names = kind.elts if isinstance(kind, ast.Tuple) else [kind]
    return any(
        (isinstance(n, ast.Name) and n.id in BROAD)
        or (isinstance(n, ast.Attribute) and n.attr in BROAD)
        for n in names
    )


def own_nodes(body):
    """The nodes of a handler body, not those of a function or lambda
    defined inside it (a `raise` there is not a re-raise)."""
    nested = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
    stack = [node for node in body if not isinstance(node, nested)]
    while stack:
        node = stack.pop()
        yield node
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, nested):
                stack.append(child)


def uses(node: ast.AST, name: str | None) -> bool:
    return name is not None and any(
        isinstance(n, ast.Name) and n.id == name for n in ast.walk(node)
    )


def keeps_the_error(handler: ast.ExceptHandler) -> bool:
    for node in own_nodes(handler.body):
        if isinstance(node, ast.Raise):
            # a bare raise, or one that carries the caught error
            if node.exc is None or uses(node, handler.name):
                return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in LOG_CALLS and (
                node.func.attr in {"exception", "error", "warning", "critical"}
            ):
                return True
            if node.func.attr == "append" and uses(node, handler.name):
                return True
    return False


def silent_handlers():
    found = []
    for path in PLACES:
        tree = ast.parse(path.read_text(encoding="utf8"))
        name = str(path.relative_to(ROOT))
        for function in ast.walk(tree):
            if not isinstance(
                function, (ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                continue
            broad = sorted(
                (
                    n
                    for n in own_function_nodes(function)
                    if isinstance(n, ast.ExceptHandler) and is_broad(n)
                ),
                key=lambda n: n.lineno,
            )
            for place, node in enumerate(broad):
                if (
                    not keeps_the_error(node)
                    and (name, function.name, place) not in KEPT
                ):
                    found.append(f"{name}:{node.lineno}")
    return sorted(set(found))


def own_function_nodes(function):
    """The nodes of a function, not those of a function defined inside it
    (it is scanned for itself)."""
    stack = list(function.body)
    while stack:
        node = stack.pop()
        yield node
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                stack.append(child)


def test_no_broad_except_swallows_an_error():
    assert silent_handlers() == []


def test_the_scan_sees_a_silent_handler():
    tree = ast.parse("try:\n    x()\nexcept Exception:\n    pass\n")
    handler = next(
        n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler)
    )
    assert is_broad(handler)
    assert not keeps_the_error(handler)


def test_the_scan_accepts_a_reraise_a_note_and_a_log():
    for body in ("raise", "errors.append(error)", "logger.exception('x')"):
        tree = ast.parse(
            f"try:\n    x()\nexcept Exception as error:\n    {body}\n"
        )
        handler = next(
            n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler)
        )
        assert keeps_the_error(handler), body


def handler_of(source: str) -> ast.ExceptHandler:
    tree = ast.parse(source)
    return next(n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler))


def test_a_raise_in_a_nested_function_is_not_a_reraise():
    source = (
        "try:\n    x()\nexcept Exception as error:\n"
        "    def later():\n        raise error\n"
    )
    assert not keeps_the_error(handler_of(source))


def test_an_append_that_does_not_carry_the_error_is_not_keeping_it():
    source = "try:\n    x()\nexcept Exception as error:\n    seen.append(1)\n"
    assert not keeps_the_error(handler_of(source))


def test_a_dotted_exception_name_is_broad():
    source = "try:\n    x()\nexcept builtins.Exception:\n    pass\n"
    assert is_broad(handler_of(source))
