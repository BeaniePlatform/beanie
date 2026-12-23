"""The old 2.x names of the state and of `sync()` have a row in the one table
of deprecated members, with the new way to write them and the version that
deprecated them. The warning text and the docs page are built from that row
(`tests/odm/state/test_old_state_names_are_deprecated.py`,
`tests/docs_odm/test_names_page_1880.py`)."""

import pytest

from beanie._deprecation import MEMBERS

ROWS = [
    ("Document.sync()", "Document.refresh()"),
    ("Document.is_changed", "Document.beanie_state.is_changed"),
    ("Document.has_changed", "Document.beanie_state.has_changed"),
    ("Document.get_changes()", "Document.beanie_state.changes()"),
    (
        "Document.get_previous_changes()",
        "Document.beanie_state.previous_changes()",
    ),
    ("Document.rollback()", "Document.beanie_state.rollback()"),
    ("Document.get_saved_state()", "Document.beanie_state.saved_state"),
    (
        "Document.get_previous_saved_state()",
        "Document.beanie_state.previous_saved_state",
    ),
]


@pytest.mark.parametrize("old, new", ROWS)
def test_an_old_state_name_has_a_row_with_the_new_way_and_the_version(
    old, new
):
    assert MEMBERS[old].new == new
    assert MEMBERS[old].since == "3.0"
