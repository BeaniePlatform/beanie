"""No text of the notebook is cut with a bare ellipsis (Roman, 2026-12-02,
question 31: a limit never stays silent). The guard reads the sources of the
notebook and finds every string that holds "..." or the ellipsis sign, in any
form of writing (a sum, an f-string, a join), except the words that say
something else ("{...} 3 keys")."""

import ast

from tests.support.process import REPOSITORY

ROOT = REPOSITORY
FILES = [
    *sorted((ROOT / "beanie" / "platform" / "admin").glob("_notebook*.py")),
    *sorted((ROOT / "beanie" / "notebook" / "_container").glob("*.py")),
    *sorted((ROOT / "beanie" / "notebook" / "_kernel").glob("*.py")),
]
# texts that hold the dots for another reason: a dict shown as "{...} N keys"
# and the placeholder of a digest in "name@sha256:..."
ALLOWED = ("{...}", "sha256:...")


def docstrings(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(
            node,
            ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
        ):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                found.add(id(first.value))
    return found


def ellipses(source: str) -> list[int]:
    """The lines of a source that hold a bare ellipsis in a string."""
    tree = ast.parse(source)
    skip = docstrings(tree)
    lines = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in skip
            and ("..." in node.value or "…" in node.value)
            and not any(word in node.value for word in ALLOWED)
        ):
            lines.append(node.lineno)
    return sorted(lines)


def test_the_guard_reads_the_notebook_files():
    names = {f.name for f in FILES}
    assert "_notebooks.py" in names
    assert "values.py" in names
    assert "worker.py" in names


def test_no_string_of_the_notebook_holds_a_bare_ellipsis():
    found = [
        f"{f.relative_to(ROOT)}:{n}"
        for f in FILES
        for n in ellipses(f.read_text(encoding="utf-8"))
    ]
    assert found == []


def test_the_guard_finds_every_form_of_a_bare_ellipsis():
    forms = [
        'x = text[:size] + "..."',
        "x = text[: size] + '...'",
        'x = f"{text[:size]}..."',
        'x = "".join([text[:size], "..."])',
        'x = text[:size] + "…"',
        'x = "{}...".format(text[:size])',
        'x = f"{{...}}{text[:size]}..."',
    ]
    for form in forms:
        assert ellipses(form) == [1], form


def test_the_guard_leaves_the_words_that_say_something_else():
    assert ellipses('x = f"{{...}} {len(value)} keys"') == []
    assert ellipses('x = "pinned (name@sha256:...)"') == []
    assert ellipses('"""Cut with ... in a docstring."""\nx = 1') == []
    assert ellipses("def f():\n    '''about ...'''\n    return 1") == []
