"""Every error Beanie raises has a text, and a package may not raise more
errors without a hint than it does today (BEANI-1085, decision 12 A of Roman:
`BeanieError(message, *, hint=None, code=None)`).

The rule has two parts, both read from the source with `ast`:

1. No empty text, anywhere: `raise SomeError(...)` where the text is missing
   or is `""`, and `raise SomeError` without a call. The places that still do
   it wait for the decision on BEANI-1989 and are listed in `EMPTY_TEXT`
   (file and class, with the number of raises). The list may only shrink.
2. A hint: the number of raises without `hint=` of every package is at most
   the number in `WITHOUT_HINT`. A new raise must come with a hint, or the
   package is over its number and the test is red. When texts get hints, lower
   the number (the test also fails when the number is higher than the real
   count, so a gain cannot be lost again). The aim is 0 for `_odm`, `auth`
   and `admin`.

An error class is a name of `beanie.exceptions.__all__`. Limit of the scan:
it sees `raise Class(...)`, `raise Class` and an error that a helper builds
(`return Class(...)`, any `Class(...)` outside a raise), and a call without a
hint of a helper of the same file that passes its own `hint` parameter on to
the error (`_problem(text)` for `def _problem(text, hint=None)`). It does not
see a class imported under another name; the class of a helper is checked
where it is built. Not counted: the
package `beanie/exceptions` itself and the wrappers of driver errors.

Mutation: add `raise QueryError("x")` to a file of `_odm` (the count goes up
and the test fails), or `raise QueryError()` anywhere (an empty text).
"""

import ast
from collections import Counter
from pathlib import Path

import beanie
import beanie.exceptions as exceptions

ROOT = Path(beanie.__file__).parent
ERRORS = frozenset(
    name
    for name in exceptions.__all__
    if isinstance(getattr(exceptions, name), type)
)

# Classes whose constructor writes the hint itself (the raise gives numbers,
# not a text, or it is a signal that nobody shows), so a raise without
# `hint=` is complete.
SELF_HINTING = frozenset(
    {
        "AccountNotLinkedError",
        "BadCredentialsError",
        "BadSecondStepError",
        "ExpectedCountError",
        "NoSecondStepError",
        "NotAllowedError",
        "PanelRefusalError",
        "TooManyAttemptsError",
        "UnauthenticatedError",
        "UnknownPolicyError",
    }
)

# (file, class) -> raises with an empty text. BEANI-1989 waits for Roman.
EMPTY_TEXT: dict[tuple[str, str], int] = {}

# package -> raises of an error class without `hint=` (today's count).
WITHOUT_HINT: dict[str, int] = {}


def _name(node: ast.expr) -> str:
    if isinstance(node, ast.Attribute):
        # `click.UsageError` is the text a command line prints, it has no
        # `hint=`: it is not an error class of beanie
        if isinstance(node.value, ast.Name) and node.value.id == "click":
            return ""
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _hint_parameters(tree: ast.Module) -> dict[str, int]:
    """The helpers of one file that pass a parameter of their own to `hint=`
    of the error they build (`def _problem(text, hint=None)` with
    `Error(text, hint=hint)`), with the place of that parameter in a call
    (counted without `self`). A call of such a helper without a hint builds an
    error without one."""
    found: dict[str, int] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        params = [a.arg for a in node.args.posonlyargs + node.args.args]
        if params[:1] in (["self"], ["cls"]):
            params = params[1:]
        for call in ast.walk(node):
            if isinstance(call, ast.Call) and _name(call.func) in ERRORS:
                for keyword in call.keywords:
                    if (
                        keyword.arg == "hint"
                        and isinstance(keyword.value, ast.Name)
                        and keyword.value.id in params
                    ):
                        found[node.name] = params.index(keyword.value.id)
    return found


def _empty(call: ast.Call) -> bool:
    if any(keyword.arg == "message" for keyword in call.keywords):
        return False
    if not call.args:
        return True
    first = call.args[0]
    return isinstance(first, ast.Constant) and first.value == ""


def _local_third_party_error_subclasses(tree: ast.Module) -> frozenset[str]:
    """Local subclasses of a Beanie error that also inherit from a third-party
    exception (like Starlette's `AuthenticationError`), so they can escape to
    callers and must carry a text and hint."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        bases = [_name(base) for base in node.bases]
        if any(base in ERRORS for base in bases) and any(
            base and base not in ERRORS for base in bases
        ):
            found.add(node.name)
    return frozenset(found)


def _scan_tree(
    tree: ast.Module, *, relative: str, package: str
) -> tuple[Counter[tuple[str, str]], Counter[str]]:
    empty: Counter[tuple[str, str]] = Counter()
    no_hint: Counter[str] = Counter()
    local_errors = ERRORS | _local_third_party_error_subclasses(tree)
    # the calls that a `raise` holds are counted by the raise itself
    raised = {
        id(node.exc)
        for node in ast.walk(tree)
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)
    }
    helpers = _hint_parameters(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _name(node.func) in helpers:
            place = helpers[_name(node.func)]
            if len(node.args) <= place and not any(
                k.arg == "hint" or k.arg is None for k in node.keywords
            ):
                no_hint[package] += 1
        if isinstance(node, ast.Call) and id(node) not in raised:
            # an error that a helper builds and returns (`return Error(...)`)
            if (
                _name(node.func) in local_errors
                and _name(node.func) not in SELF_HINTING
                and not any(k.arg == "hint" for k in node.keywords)
            ):
                no_hint[package] += 1
            continue
        if not isinstance(node, ast.Raise) or node.exc is None:
            continue
        if isinstance(node.exc, ast.Call):
            name, call = _name(node.exc.func), node.exc
        else:
            name, call = _name(node.exc), None
        if name not in local_errors:
            continue
        if name in SELF_HINTING:
            continue
        if call is None or _empty(call):
            empty[relative, name] += 1
        if call is None or not any(k.arg == "hint" for k in call.keywords):
            no_hint[package] += 1
    return empty, no_hint


def _scan() -> tuple[Counter[tuple[str, str]], Counter[str]]:
    empty: Counter[tuple[str, str]] = Counter()
    no_hint: Counter[str] = Counter()
    for path in ROOT.rglob("*.py"):
        parts = path.relative_to(ROOT).parts
        relative = "/".join(parts)
        if (
            parts[0] == "exceptions"
            or relative == "_odm/utils/driver_errors.py"
        ):
            continue
        package = parts[0] if len(parts) > 1 else "(root)"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        file_empty, file_no_hint = _scan_tree(
            tree, relative=relative, package=package
        )
        empty.update(file_empty)
        no_hint.update(file_no_hint)
    return empty, no_hint


def test_no_error_is_raised_without_a_text():
    empty, _ = _scan()
    assert dict(empty) == EMPTY_TEXT, (
        "An error is raised without a text. Give it one (and a hint), or, "
        "if it waits for a decision, list it in EMPTY_TEXT. Now: "
        f"{dict(empty)}"
    )


def test_no_package_raises_more_errors_without_a_hint_than_today():
    _, no_hint = _scan()
    assert dict(no_hint) == WITHOUT_HINT, (
        "The number of raises without hint= changed. A new raise needs a "
        "hint; when hints were added, lower the number in WITHOUT_HINT. "
        f"Now: {dict(sorted(no_hint.items()))}"
    )


def test_the_scan_finds_the_raises_it_counts_on():
    _, no_hint = _scan()
    assert "_odm" not in no_hint  # the core is at 0: keep it there
    assert "auth" not in no_hint  # BEANI-2306: every auth error has a hint
    assert "charts" not in no_hint  # BEANI-1085: every chart error has a hint


def test_a_third_party_subclass_of_a_beanie_error_is_seen_by_the_scan():
    empty, no_hint = _scan_tree(
        ast.parse(
            "class _CSRFRejectedError(CSRFError, AuthenticationError):\n"
            "    pass\n"
            "def missing_hint():\n"
            '    raise _CSRFRejectedError("refused")\n'
            "def empty_text():\n"
            "    raise _CSRFRejectedError()\n"
            "def complete():\n"
            '    raise _CSRFRejectedError("refused", hint="Fix it.")\n'
        ),
        relative="auth/starlette/_backend.py",
        package="auth",
    )
    assert empty == {("auth/starlette/_backend.py", "_CSRFRejectedError"): 1}
    assert no_hint == {"auth": 2}


def test_an_empty_text_is_seen_by_the_scan():
    def call(source: str) -> ast.Call:
        node = ast.parse(source).body[0]
        assert isinstance(node, ast.Raise)
        assert isinstance(node.exc, ast.Call)
        return node.exc

    assert _empty(call("raise QueryError()"))
    assert _empty(call('raise QueryError("")'))
    assert not _empty(call('raise QueryError("text", hint="fix")'))


def _edges(
    value: ast.expr, constants: dict[str, str] | None = None
) -> tuple[str | None, str | None]:
    """The first and the last written text of a hint: a plain string, an
    f-string or a chain of `+`. A name of a string constant of the same file
    reads as its text. A call of `suggestion(...)` at the end is a sentence
    of its own (`; did you mean 'x'?` or nothing): the text before it is the
    last one. Any other part that is a name or a call has no text to read, it
    gives None."""
    constants = constants or {}
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value, value.value
    if isinstance(value, ast.Name) and value.id in constants:
        return constants[value.id], constants[value.id]
    if isinstance(value, ast.JoinedStr) and value.values:
        first, last = value.values[0], value.values[-1]
        return (
            first.value
            if isinstance(first, ast.Constant) and isinstance(first.value, str)
            else None,
            last.value
            if isinstance(last, ast.Constant) and isinstance(last.value, str)
            else None,
        )
    if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
        right = value.right
        if (
            isinstance(right, ast.Call)
            and isinstance(right.func, ast.Name)
            and right.func.id == "suggestion"
        ):
            return _edges(value.left, constants)[0], _edges(
                value.left, constants
            )[1]
        return (
            _edges(value.left, constants)[0],
            _edges(right, constants)[1],
        )
    return None, None


def _written_hints() -> list[tuple[str, int, str | None, str | None, bool]]:
    """Every `hint=` in the package: file, line, first and last text, and
    whether it is built from parts. A hint that is built from parts (an
    f-string, a chain of `+`) and whose first or last part cannot be read has
    None there; a bare name or call (the hint of
    another error) is not read at all."""
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        constants = {
            target.id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg == "hint":
                    first, last = _edges(keyword.value, constants)
                    found.append(
                        (
                            path.relative_to(ROOT).as_posix(),
                            keyword.value.lineno,
                            first,
                            last,
                            isinstance(
                                keyword.value, ast.JoinedStr | ast.BinOp
                            ),
                        )
                    )
    return found


def test_every_hint_is_a_sentence_that_starts_with_a_capital_letter():
    """One style (BEANI-2290): `Call insert() or save() first.` A hint is
    read after the text of the error, so it is a sentence. The first and the
    last written text of a hint are read, also in an f-string or a chain of
    `+`."""
    bad = [
        f"{file}:{line}: {(first or last or '')[:60]!r}"
        for file, line, first, last, _ in _written_hints()
        if (first is not None and not first[:1].isupper())
        or (last is not None and not last.rstrip().endswith((".", "?", "!")))
    ]
    assert not bad, f"{len(bad)} hints are not a sentence: {bad[:10]}"


def test_a_built_hint_starts_and_ends_with_a_text_that_is_read():
    """BEANI-2290 item 8: a hint made of parts (an f-string, a chain of `+`)
    that starts or ends with a name or a call was not read by the test above.
    Write a text first and last: `Collections: a, b.` (not `... + names`)."""
    bad = [
        f"{file}:{line}"
        for file, line, first, last, built in _written_hints()
        if built and (first is None or last is None)
    ]
    assert not bad, f"{len(bad)} built hints cannot be read: {bad}"


def test_the_reader_takes_a_constant_and_a_suggestion_tail():
    tree = ast.parse(
        'HINT = "Use it."\n'
        'x = E(hint=HINT + " More." + suggestion(a, b))\n'
        'y = E(hint="List: " + ", ".join(names))'
    )
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    hints = [k.value for c in calls for k in c.keywords if k.arg == "hint"]
    constants = {"HINT": "Use it."}
    assert _edges(hints[0], constants) == ("Use it.", " More.")
    assert _edges(hints[1], constants) == ("List: ", None)
