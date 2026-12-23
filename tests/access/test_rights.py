"""Rights enumeration, groups, and mode ceilings."""

from __future__ import annotations

import pytest

from beanie._modes import Mode
from beanie._rights import (
    DATA_RIGHTS,
    Group,
    Right,
    every_right,
)

pytestmark = pytest.mark.unit


def test_the_data_rights_are_the_actions_plus_export_and_history() -> None:
    data = {right.value for right in Right if right.group is Group.DATA}
    assert data == {
        "read",
        "aggregate",
        "export",
        "history",
        "insert",
        "update",
        "delete",
    }
    assert frozenset(DATA_RIGHTS) == frozenset(
        r for r in Right if r.group is Group.DATA
    )


def test_non_data_rights_start_with_a_dollar() -> None:
    for right in Right:
        if right.group is not Group.DATA:
            assert right.value.startswith("$"), right
        else:
            assert not right.value.startswith("$"), right


def test_stored_names_and_labels_of_rights() -> None:
    assert Right.EXPORT.value == "export"
    assert Right.HISTORY.value == "history"
    assert Right.NOTEBOOK.value == "$tools:notebook-direct"
    assert Right.ASSISTANT.value == "$tools:assistant"
    assert Right.MANAGE_USERS.value == "$admin:users"
    assert Right.MANAGE_ROLES.value == "$admin:roles"
    assert Right.MANAGE_TOKENS.value == "$admin:tokens"
    assert Right.APPROVE_ACCOUNTS.value == "$admin:approve"
    assert Right.READ.label == "View"
    assert Right.QUERY.label == "Query"


def test_mode_rights_grow_monotonically_with_mode_order() -> None:
    ro = Mode.READ_ONLY.rights
    nd = Mode.NO_DELETE.rights
    full = Mode.FULL.rights
    assert ro < nd < full == frozenset(DATA_RIGHTS)
    assert Right.READ in ro
    assert Right.EDIT not in ro
    assert Right.EDIT in nd
    assert Right.DELETE not in nd
    assert Right.DELETE in full


def test_every_right_is_all_members_of_right() -> None:
    assert every_right() == frozenset(Right)
