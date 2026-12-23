"""The number of a limit of the notebook is written once, in the model
(BEANI-1919): a constant that holds a plain number, or a cut with a plain
number as its size, is a second place for it."""

import re

from tests.support.process import REPOSITORY

ROOT = REPOSITORY
FILES = (
    sorted((ROOT / "beanie" / "platform" / "admin").glob("_notebook*.py"))
    + sorted((ROOT / "beanie" / "notebook" / "_kernel").glob("*.py"))
    + [ROOT / "beanie" / "platform" / "admin" / "_security.py"]
)
MODEL = ROOT / "beanie" / "notebook" / "_limits.py"
# limits that are not the limits of what a notebook holds or shows: the line
# of the process protocol, the kernel wire/buffer constants, and the wait for
# a wrong token of the gateway (MAX_BODY is the body of every other route of
# the panel)
OTHER = {
    "MAX_LINE",
    "MAX_DELAY",
    "MAX_WAITING",
    "MAX_BODY",
    "MAX_ITEMS",
    "MAX_MESSAGE",
    "MAX_MODELS",
    "MAX_RIGHTS",
    "MAX_READS",
    "MAX_NAME",
    "MAX_DEPTH",
    "MAX_OUTPUT",
    "MAX_SCRUBBERS",
    "MAX_LOGIN",
    "MAX_CELL_CHARTS",
    "MAX_JSON_OBJECTS",
}
LITERAL = re.compile(r"^((?:MAX|IMPORT)_[A-Z_]+)\s*=\s*[\d_. *]+(?:#.*)?$")
CUT_WITH_NUMBER = re.compile(
    r"\b(?:cut|cut_inline|text_of)\(\s*[^()]*(?:\([^()]*\))?[^()]*,\s*"
    r"[\d_]{2,}\s*[,)]"
)


def lines():
    for path in FILES:
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), 1
        ):
            yield path, number, line


def test_the_guard_reads_the_files_and_the_model_exists():
    assert MODEL.exists()
    names = {f.name for f in FILES}
    assert {"_notebooks.py", "values.py"} <= names


def test_no_constant_of_the_notebook_holds_a_plain_number():
    found = [
        f"{p.relative_to(ROOT)}:{n}"
        for p, n, line in lines()
        if (m := LITERAL.match(line)) and m[1] not in OTHER
    ]
    assert found == []


def test_no_cut_of_the_notebook_has_a_plain_number_as_its_size():
    found = [
        f"{p.relative_to(ROOT)}:{n}"
        for p, n, line in lines()
        if CUT_WITH_NUMBER.search(line)
    ]
    assert found == []


def test_the_guard_finds_what_it_looks_for():
    assert LITERAL.match("MAX_CELLS = 60")
    assert LITERAL.match("MAX_UPLOAD = 64 * 1024 * 1024  # bytes")
    assert not LITERAL.match("MAX_CELLS = LIMITS.max_cells")
    assert CUT_WITH_NUMBER.search('cut(str(error), 500, "message")')
    assert CUT_WITH_NUMBER.search("cut_inline(title.strip(), 60)")
    assert not CUT_WITH_NUMBER.search("cut(text, LIMITS.max_text)")
