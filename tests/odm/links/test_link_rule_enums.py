"""The rule enums of a write and a delete cascade have fixed members whose
value is their name, and each member equals its own text."""

import pytest

from beanie.fields import DeleteRules, WriteRules

pytestmark = pytest.mark.contract


def test_the_members_of_the_rule_enums():
    assert [member.value for member in DeleteRules] == [
        "DO_NOTHING",
        "DELETE_LINKS",
    ]
    assert [member.value for member in WriteRules] == ["DO_NOTHING", "WRITE"]


def test_a_member_equals_its_text():
    assert DeleteRules.DELETE_LINKS == "DELETE_LINKS"
    assert WriteRules.WRITE == "WRITE"
