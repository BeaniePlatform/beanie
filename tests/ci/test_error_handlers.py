"""BEANI-1083 (arch-errors-06, variant B of the task, no decision needed): the
rules for the places that decide what an error shows or records are kept by a
scan of the code:

1. a broad `except` (`Exception`, `BaseException`, bare) re-raises, writes to a
   logger, or uses the error it caught (passes it on, shows its text). A
   handler that does none of it is listed in SILENT with the reason, so a new
   silent one is a test failure and a reason has to be written;
2. the text of an error is not sent to a client as `HTMLResponse(str(error))`
   (an HTML page of an error text is an XSS the day an input reaches the text);
3. a named logger is `beanie` or `beanie.<area>` (or `__name__`).

The scan reads the tracked Python files of beanie/ and notebook/ with `ast`.
"""

import ast
import pathlib
import subprocess

import pytest

from tests.support.process import REPOSITORY

ROOT = REPOSITORY
LOG_METHODS = {
    "exception",
    "error",
    "warning",
    "warn",
    "info",
    "debug",
    "critical",
    "log",
}

# (path, function) -> why the handler is silent
SILENT = {
    (
        "beanie/notebook/_kernel/values.py",
        "_row",
    ): "a model that cannot dump is shown with repr",
    (
        "beanie/notebook/_kernel/values.py",
        "rows_of",
    ): "a table object that cannot give rows is shown as text",
}


# (path, function) -> how many `suppress(Exception)` the function holds and
# why they stay: each one is cleanup of something that is going away, and the
# real outcome is raised or checked next to it. Any other `suppress(Exception)`
# hides an error like a silent `except` and logs the type instead.
SUPPRESSED = {
    (
        "beanie/notebook/_container/bridge.py",
        "close",
    ): (
        2,
        "closing the session: the exit note and the channel are best effort",
    ),
    (
        "beanie/notebook/_container/engine.py",
        "go",
    ): (
        2,
        "the container is removed or stopped; stop() checks that it is gone and raises",
    ),
    (
        "beanie/notebook/_container/engine.py",
        "_pump",
    ): (
        1,
        "the stream ended: the end marker is dropped when the queue is closed",
    ),
    (
        "beanie/notebook/_container/engine.py",
        "write_line",
    ): (
        1,
        "the socket of a pipe that does not read is closed, and the error that follows is raised",
    ),
    (
        "beanie/notebook/_container/engine.py",
        "close",
    ): (2, "closing the response and the socket of a stream"),
    (
        "beanie/notebook/_container/relay.py",
        "_shut",
    ): (1, "waiting for a writer to close: it may be broken already"),
    (
        "beanie/notebook/_kernel/worker.py",
        "serve",
    ): (1, "closing the notebook client on worker shutdown is best effort"),
    (
        "beanie/platform/admin/_notebooks.py",
        "kill",
    ): (1, "waiting for a killed process"),
    (
        "beanie/executors/_notebook_image.py",
        "_run_once",
    ): (
        2,
        "killing and removing the check container, the engine removes what it can",
    ),
    (
        "beanie/platform/mcp/_router.py",
        "_http",
    ): (
        1,
        "the closing frame of a stream whose token was revoked: the client may be gone",
    ),
    (
        "beanie/notebook/_kernel/supervisor.py",
        "kill",
    ): (1, "closing the socket of a worker that is killed"),
    (
        "beanie/notebook/_kernel/values.py",
        "outputs_for",
    ): (
        1,
        "the total of a table: a value without len() keeps the count of the rows shown",
    ),
}


def tracked_python(root: pathlib.Path = ROOT):
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "beanie", "notebook"],
        check=True,
        capture_output=True,
    ).stdout.decode("utf8")
    for name in listing.split("\0"):
        path = root / name
        if name.endswith(".py") and path.is_file():
            yield name, path.read_text(encoding="utf8")


def _broad(handler: ast.ExceptHandler) -> bool:
    kind = handler.type
    if kind is None:
        return True
    names = (
        [ast.unparse(item) for item in kind.elts]
        if isinstance(kind, ast.Tuple)
        else [ast.unparse(kind)]
    )
    return any(name in ("Exception", "BaseException") for name in names)


def _handled(handler: ast.ExceptHandler) -> bool:
    for node in ast.walk(handler):
        if isinstance(node, ast.Raise):
            return True
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in LOG_METHODS
        ):
            return True
        if (
            handler.name
            and isinstance(node, ast.Name)
            and node.id == handler.name
            and isinstance(node.ctx, ast.Load)
        ):
            return True
    return False


def _functions(tree: ast.AST):
    """Every node with the name of the function around it."""
    stack: list[tuple[ast.AST, str]] = [(tree, "<module>")]
    while stack:
        node, where = stack.pop()
        yield node, where
        for child in ast.iter_child_nodes(node):
            inner = (
                child.name
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                else where
            )
            stack.append((child, inner))


def silent_handlers(source: str) -> list[tuple[int, str]]:
    """The (line, function) of the broad handlers that do nothing with the
    error."""
    return [
        (node.lineno, where)
        for node, where in _functions(ast.parse(source))
        if isinstance(node, ast.ExceptHandler)
        and _broad(node)
        and not _handled(node)
    ]


def _is_broad_suppress(node: ast.Call) -> bool:
    return ast.unparse(node.func).split(".")[-1] == "suppress" and any(
        ast.unparse(arg) in ("Exception", "BaseException") for arg in node.args
    )


def suppressed(source: str) -> list[tuple[int, str]]:
    """The (line, function) of every `suppress(Exception)` (or BaseException)."""
    return [
        (node.lineno, where)
        for node, where in _functions(ast.parse(source))
        if isinstance(node, ast.Call) and _is_broad_suppress(node)
    ]


def html_of_error_text(source: str) -> list[int]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and ast.unparse(node.func).endswith("HTMLResponse")
            and node.args
            and isinstance(node.args[0], ast.Call)
            and ast.unparse(node.args[0].func) == "str"
        ):
            found.append(node.lineno)
    return found


def logger_names(source: str) -> list[tuple[int, str]]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and ast.unparse(node.func) == "logging.getLogger"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            found.append((node.lineno, node.args[0].value))
    return found


def test_a_broad_except_reraises_logs_or_uses_the_error():
    problems = []
    for name, source in tracked_python():
        for line, where in silent_handlers(source):
            if (name, where) not in SILENT:
                problems.append(f"{name}:{line} in {where}")
    assert not problems, (
        "a broad except that neither re-raises, logs nor uses the error "
        "(BEANI-1083): " + "; ".join(problems)
    )


def test_every_silent_place_still_exists():
    seen = {
        (name, where)
        for name, source in tracked_python()
        for _, where in silent_handlers(source)
    }
    stale = sorted(set(SILENT) - seen)
    assert not stale, f"remove from SILENT, the handler is gone: {stale}"


def _suppressed_counts() -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    for name, source in tracked_python():
        for _, where in suppressed(source):
            counts[name, where] = counts.get((name, where), 0) + 1
    return counts


def test_suppress_exception_is_listed_with_its_reason():
    counts = _suppressed_counts()
    wrong = sorted(
        f"{key[0]} in {key[1]}: {found} found, {SUPPRESSED.get(key, (0,))[0]} listed"
        for key, found in counts.items()
        if SUPPRESSED.get(key, (0,))[0] != found
    )
    stale = sorted(set(SUPPRESSED) - set(counts))
    assert not wrong, (
        "suppress(Exception) hides an error like a silent except: log the "
        "type, or list it in SUPPRESSED with the reason (BEANI-1083): "
        + "; ".join(wrong)
    )
    assert not stale, f"remove from SUPPRESSED, it is gone: {stale}"


def test_a_function_holds_at_most_one_silent_handler():
    """The list SILENT is by function: a second silent handler in a listed
    function would pass unseen."""
    many = []
    for name, source in tracked_python():
        counts: dict[str, int] = {}
        for _, where in silent_handlers(source):
            counts[where] = counts.get(where, 0) + 1
        many += [(name, w) for w, n in counts.items() if n > 1]
    assert not many, f"two silent handlers in one function: {many}"


def test_no_response_is_html_made_of_the_text_of_an_error():
    found = [
        f"{name}:{line}"
        for name, source in tracked_python()
        for line in html_of_error_text(source)
    ]
    assert not found, f"HTMLResponse(str(...)): {found}"


def test_a_named_logger_is_beanie_or_beanie_dot_area():
    wrong = [
        f"{name}:{line} {logger!r}"
        for name, source in tracked_python()
        for line, logger in logger_names(source)
        if logger != "beanie" and not logger.startswith("beanie.")
    ]
    assert not wrong, f"logger names outside the beanie scheme: {wrong}"


@pytest.mark.parametrize(
    "source, expected",
    [
        ("try:\n    f()\nexcept Exception:\n    pass\n", 1),
        ("try:\n    f()\nexcept:\n    pass\n", 1),
        ("try:\n    f()\nexcept (OSError, Exception):\n    pass\n", 1),
        ("try:\n    f()\nexcept Exception:\n    raise\n", 0),
        ("try:\n    f()\nexcept Exception as e:\n    log.warning(e)\n", 0),
        ("try:\n    f()\nexcept Exception as e:\n    return str(e)\n", 0),
        ("try:\n    f()\nexcept OSError:\n    pass\n", 0),
    ],
)
def test_the_scan_of_handlers(source, expected):
    assert len(silent_handlers(source)) == expected


def test_the_scan_of_suppress():
    assert len(suppressed("with suppress(Exception):\n    f()\n")) == 1
    assert (
        len(
            suppressed(
                "with contextlib.suppress(OSError, BaseException):\n    f()\n"
            )
        )
        == 1
    )
    assert suppressed("with contextlib.suppress(OSError):\n    f()\n") == []


def test_the_scan_finds_html_of_an_error_text_and_a_foreign_logger():
    assert html_of_error_text("r = HTMLResponse(str(error))\n") == [1]
    assert html_of_error_text("r = HTMLResponse('fixed text')\n") == []
    assert logger_names("import logging\nlogging.getLogger('x')\n") == [
        (2, "x")
    ]
