"""BEANI-504, 506: every cell of the table of hooks (tests/docs_odm/actions_expected.py) has a row
in docs/odm/actions.md, and the page says what `skip_actions` accepts."""

import re

from tests.docs_odm.actions_expected import EXPECTED
from tests.support.process import REPOSITORY

PAGE = (REPOSITORY / "docs" / "odm" / "actions.md").read_text()
SECTION = PAGE.split("### Every operation, one row each", 1)[1].split(
    "These calls do not run actions", 1
)[0]


def _first_column_names() -> set[str]:
    names: set[str] = set()
    for line in SECTION.splitlines():
        if line.startswith("| ") and not line.startswith("| Operation"):
            first = line.split("|")[1]
            names.update(re.findall(r"`([^`]+)`", first))
    return names


def test_every_cell_has_a_row_in_the_page():
    missing = set(EXPECTED) - _first_column_names()
    assert not missing, (
        f"cells without a row in docs/odm/actions.md: {missing}"
    )


def test_no_row_names_a_cell_that_does_not_exist():
    extra = _first_column_names() - set(EXPECTED)
    assert not extra, (
        f"rows without a cell in tests/docs_odm/actions_expected.py: {extra}"
    )


EVENTS = {
    "ValidateOnSave", "Insert", "Replace", "Save", "SaveChanges", "Update",
    "Delete", "Restore",
}  # fmt: skip


def _rows() -> list[tuple[set[str], set[str]]]:
    rows = []
    for line in SECTION.splitlines():
        if line.startswith("| ") and not line.startswith("| Operation"):
            first, second = line.split("|")[1:3]
            text = re.sub(r"\([^)]*\)", "", second)
            mentioned = set(re.findall(r"`([^`]+)`", text)) & EVENTS
            rows.append((set(re.findall(r"`([^`]+)`", first)), mentioned))
    return rows


def test_the_events_of_a_row_are_the_events_of_its_cells():
    wrong = []
    for names, mentioned in _rows():
        recorded = {
            entry.rsplit(".", 1)[1]
            for name in names
            for entry in EXPECTED[name]
            if entry != "--queued--"
        }
        # a row of a call with a writer names the events only in general
        # ("the before actions"), it may name fewer than its cells record
        queued = all(name.startswith("W ") for name in names)
        if not mentioned <= recorded or (not queued and recorded != mentioned):
            wrong.append((sorted(names), sorted(mentioned), sorted(recorded)))
    assert not wrong, f"rows whose events differ from the cells: {wrong}"


def test_the_page_says_a_bare_string_skip_is_an_error():
    assert 'skip_actions="BEFORE"' in PAGE
    assert "`QueryError`" in PAGE
