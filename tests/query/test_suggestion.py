"""Unit tests for close-match query error suggestions."""

import pytest

from beanie._odm.utils.close_match import close_match
from beanie.platform.explore._errors import suggestion

pytestmark = pytest.mark.unit


def test_close_match_returns_formatted_suggestion():
    assert (
        suggestion("flter", ["filter", "sort", "limit"])
        == "; did you mean 'filter'?"
    )


def test_exact_match_returns_that_choice():
    assert (
        suggestion("orders", ["customers", "orders", "products"])
        == "; did you mean 'orders'?"
    )


def test_closest_candidate_wins_over_weaker_match():
    assert (
        suggestion("group_b", ["group", "group_by", "sort"])
        == "; did you mean 'group_by'?"
    )


def test_ordering_of_choices_is_deterministic_on_ties():
    first = suggestion("cat", ["bat", "hat", "mat"])
    second = suggestion("cat", ["mat", "hat", "bat"])
    assert first == second == "; did you mean 'mat'?"


def test_choices_can_be_any_iterable():
    choices = (name for name in ("sort", "select", "sample"))
    assert suggestion("selct", choices) == "; did you mean 'select'?"


def test_empty_choices_returns_empty_string():
    assert suggestion("filter", []) == ""


def test_unrelated_word_returns_empty_string():
    assert suggestion("zzzzzzzz", ["filter", "sort", "limit"]) == ""


def test_close_match_cutoff_makes_match_stricter():
    assert close_match("forwrd", ["forward"]) == "forward"
    assert close_match("forwrd", ["forward"], cutoff=0.95) is None
