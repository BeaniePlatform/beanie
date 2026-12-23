"""A hint says what to do, not "see the text" (BEANI-2290, item 5).

The hint is read after the text of the error, so `Fix the step as the text
says.` adds nothing. A hint names the fix: the list of the allowed values, an
example, or the hint of the error that was wrapped."""

import ast
import re
from pathlib import Path

import beanie

ROOT = Path(beanie.__file__).parent
POINTS_BACK = ("the text says", "in the text", "as the text")


def _strings(value: ast.expr) -> list[str]:
    return [
        node.value
        for node in ast.walk(value)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def _hints() -> list[tuple[str, int, str]]:
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if keyword.arg == "hint":
                        found.append(
                            (
                                path.relative_to(ROOT).as_posix(),
                                keyword.value.lineno,
                                " ".join(_strings(keyword.value)),
                            )
                        )
    return found


def test_no_hint_only_points_back_to_the_text():
    bad = [
        f"{file}:{line}: {text[:70]!r}"
        for file, line, text in _hints()
        if any(phrase in text.lower() for phrase in POINTS_BACK)
    ]
    assert not bad, f"{len(bad)} hints point back to the text: {bad}"


def test_the_scan_sees_a_hint_that_points_back():
    tree = ast.parse('raise E("x", hint="Fix the step as the text says.")')
    call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call))
    text = " ".join(_strings(call.keywords[0].value))
    assert any(phrase in text.lower() for phrase in POINTS_BACK)


# BEANI-2290 item 6: a hint that names a button or a form names the real one
LABELS = {
    "platform/admin/_notebooks.py": (
        "Stop the running cell",
        ">Stop the running cell<",
        "notebook.html",
    ),
    "platform/admin/_assistant.py": ("New", ">New<", "_chat.html"),
    "platform/admin/_analysis.py": (
        "Add a step",
        "+ Add a step",
        "analysis.html",
    ),
}
OLD_WORDS = ("stop button", "chat menu", "step form")


def test_a_hint_names_the_real_label_of_the_page():
    hints = _hints()
    for file, (label, markup, template) in LABELS.items():
        page = (
            ROOT / "platform" / "admin" / "templates" / template
        ).read_text("utf-8")
        assert markup in page, (label, template)
        named = [text for f, _, text in hints if f == file and label in text]
        assert named, f"{file}: no hint names {label!r}"
    bad = [
        f"{file}:{line}"
        for file, line, text in hints
        if any(word in text.lower() for word in OLD_WORDS)
    ]
    assert not bad, f"labels that the page does not have: {bad}"


# BEANI-2290 item 9: a full stop right after a value to copy reads as a part
# of the value (`unix:/path.`). The value is in backticks or quotes, or ends
# in a bracket.
ENDING_EXAMPLE = re.compile(r"(?:for example|example:)\s+(\S+)\.$", re.I)


def _ends_with_a_bare_value(text: str) -> bool:
    """The hint ends with `for example VALUE.` where VALUE is one word that
    holds a mark of a value to copy and is not closed by a bracket or a quote."""
    found = ENDING_EXAMPLE.search(text.strip())
    if found is None:
        return False
    value = found.group(1)
    return (value[-1].isalnum() or value[-1] == "_") and any(
        mark in value for mark in "|:/=.,"
    )


def test_a_value_to_copy_at_the_end_of_a_hint_is_in_quotes():
    bad = [
        f"{file}:{line}: ...{text[-50:]!r}"
        for file, line, text in _hints()
        if _ends_with_a_bare_value(text)
    ]
    assert not bad, f"{len(bad)} hints end with a bare value: {bad}"


def test_the_bare_value_reader_sees_the_cases():
    assert _ends_with_a_bare_value("Use it, for example unix:/run/a.sock.")
    assert _ends_with_a_bare_value("Use it, for example 0.8.")
    assert not _ends_with_a_bare_value("Use it, for example `unix:/a`.")
    assert not _ends_with_a_bare_value("Use it, for example 'a.b'.")
    assert not _ends_with_a_bare_value("Use it, for example f(x).")
    assert not _ends_with_a_bare_value("Use it.")
