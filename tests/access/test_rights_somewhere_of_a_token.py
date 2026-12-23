"""The rights a person holds somewhere are narrowed by their token: its rights and, for data, its ceiling."""

from __future__ import annotations

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR, TokenLimit
from beanie.platform.access._role import effective

pytestmark = pytest.mark.unit


def test_a_token_keeps_only_its_own_rights_and_its_data_ceiling() -> None:
    held = effective(
        [ADMINISTRATOR],
        limit=TokenLimit(
            mode=Mode.READ_ONLY,
            rights={Right.READ, Right.EDIT, Right.ASSISTANT},
        ),
    ).rights_somewhere()
    assert held == {Right.READ, Right.ASSISTANT}


def test_a_person_without_a_token_keeps_every_right_of_the_roles() -> None:
    held = effective([ADMINISTRATOR]).rights_somewhere()
    assert {Right.READ, Right.EDIT, Right.ASSISTANT} <= held
