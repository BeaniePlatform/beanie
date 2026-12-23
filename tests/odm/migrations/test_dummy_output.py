"""Unit tests for DummyOutput and _lay_over value merging semantics."""

import copy

import pytest
from pydantic import BaseModel

from beanie.migrations._controllers._iterative import DummyOutput, _lay_over

# Ignore nested-write deprecation warnings here: this file tests DummyOutput
# merging semantics; the deprecation warnings are verified in
# test_nested_output_deprecation.py.
pytestmark = [
    pytest.mark.unit,
    pytest.mark.filterwarnings(
        "ignore:writing into the nested name:DeprecationWarning"
    ),
]


class TagPart(BaseModel):
    label: str = "t"


def test_assigned_values_are_kept_as_assigned() -> None:
    output = DummyOutput()
    tag = TagPart(label="x")
    output.text = "a"
    output.number = 7
    output.nothing = None
    output.items = [1, 2]
    output.model = tag

    result = _lay_over({"text": "old", "number": 1, "other": "keep"}, output)

    assert result["text"] == "a"
    assert result["number"] == 7
    assert result["nothing"] is None
    assert result["items"] == [1, 2]
    assert result["model"] is tag
    assert result["other"] == "keep"


def test_nothing_assigned_gives_the_base_back_unchanged() -> None:
    base = {"title": "a", "meta": {"rank": 2}}

    result = _lay_over(base, DummyOutput())

    assert result == {"title": "a", "meta": {"rank": 2}}


def test_the_base_is_not_changed_by_laying_over() -> None:
    base = {"count": 1, "address": {"city": "old", "postal": "1"}}
    output = DummyOutput()
    output.count = 2
    output.address.city = "new"

    _lay_over(base, output)

    assert base == {"count": 1, "address": {"city": "old", "postal": "1"}}


def test_a_whole_dict_replaces_the_old_value() -> None:
    output = DummyOutput()
    output.data = {"new": 1}
    output.cleared = {}

    result = _lay_over(
        {"data": {"old": 1, "extra": 2}, "cleared": {"key": 1}}, output
    )

    assert result["data"] == {"new": 1}
    assert result["cleared"] == {}


def test_a_list_replaces_the_old_list() -> None:
    output = DummyOutput()
    output.items = [9]

    assert _lay_over({"items": [1, 2, 3]}, output)["items"] == [9]


def test_an_assignment_inside_a_nested_value_changes_only_that_key() -> None:
    output = DummyOutput()
    output.address.city = "x"

    result = _lay_over({"address": {"city": "a", "postal": "1"}}, output)

    assert result == {"address": {"city": "x", "postal": "1"}}


def test_a_nested_assignment_works_without_creating_the_parent_first() -> None:
    output = DummyOutput()
    output.address.city = "x"

    assert _lay_over({}, output) == {"address": {"city": "x"}}
    assert _lay_over({"address": None}, output) == {"address": {"city": "x"}}


def test_deeper_nesting_merges_at_every_level() -> None:
    output = DummyOutput()
    output.region.city.code = 1

    result = _lay_over(
        {"region": {"city": {"code": 0, "name": "old"}, "country": "us"}},
        output,
    )

    assert result == {
        "region": {"city": {"code": 1, "name": "old"}, "country": "us"}
    }


def test_two_nested_assignments_to_the_same_name_both_count() -> None:
    output = DummyOutput()
    output.address.city = "x"
    output.address.postal = "9"

    result = _lay_over(
        {"address": {"city": "a", "postal": "1", "country": "us"}}, output
    )

    assert result == {"address": {"city": "x", "postal": "9", "country": "us"}}


def test_reading_alone_changes_nothing() -> None:
    output = DummyOutput()
    _ = output.address
    _ = output.address.city
    _ = output.somewhere.deep.down
    _ = output.top_level

    base = {"address": {"city": "a", "postal": "1"}, "top_level": 3}

    assert _lay_over(base, output) == {
        "address": {"city": "a", "postal": "1"},
        "top_level": 3,
    }
    assert "somewhere" not in _lay_over(base, output)


@pytest.mark.parametrize(
    "value", ["text", 5, [1, 2], {"key": "value"}, None, TagPart(label="q")]
)
def test_a_read_gives_back_a_plain_assigned_value(value: object) -> None:
    output = DummyOutput()
    output.name = value

    assert output.name == value


def test_the_last_assignment_to_a_name_wins() -> None:
    output = DummyOutput()
    output.name = "first"
    output.name = "second"

    assert _lay_over({"name": "old"}, output)["name"] == "second"


def test_a_whole_dict_after_a_nested_assignment_wins() -> None:
    output = DummyOutput()
    output.data.key = 1
    output.data = {"new": 2}

    assert _lay_over({"data": {"old": 0}}, output)["data"] == {"new": 2}


def test_a_nested_assignment_after_a_whole_dict_is_a_python_error() -> None:
    output = DummyOutput()
    output.data = {"old": 1}

    with pytest.raises(AttributeError):
        output.data.key = 2

    assert _lay_over({"data": {}}, output)["data"] == {"old": 1}


def test_a_plain_value_assigned_after_a_nested_one_replaces_it() -> None:
    output = DummyOutput()
    output.address.city = "x"
    output.address = "just text"

    assert _lay_over({"address": {"city": "a"}}, output)["address"] == (
        "just text"
    )


def test_every_output_object_starts_empty() -> None:
    first = DummyOutput()
    second = DummyOutput()
    first.count = 1
    first.address.city = "new"

    assert _lay_over({"count": 0, "address": {"city": "old"}}, second) == {
        "count": 0,
        "address": {"city": "old"},
    }


def test_special_names_are_not_taken_for_fields() -> None:
    output = DummyOutput()

    assert not hasattr(output, "__no_such_special__")
    assert copy.deepcopy(output) is not output
