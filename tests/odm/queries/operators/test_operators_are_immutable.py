"""An operator cannot be changed after it is made: setting a field raises
UsageError with a hint, and a copy or a deep copy of an operator is an
operator of the same type with the same query."""

import copy

import pytest

from beanie.exceptions import UsageError
from beanie.operators import (
    GT,
    NE,
    AddToSet,
    All,
    And,
    BitsAllSet,
    Box,
    ElemMatch,
    Eq,
    Exists,
    In,
    Inc,
    Mod,
    Near,
    Nor,
    Not,
    Or,
    Push,
    RegEx,
    Set,
    Size,
    Text,
    Type,
    Unset,
)

pytestmark = pytest.mark.unit

SAMPLES = {
    "Eq": lambda: Eq("a", 1),
    "GT": lambda: GT("a", 1),
    "NE": lambda: NE("a", 1),
    "In": lambda: In("a", [1, 2]),
    "And": lambda: And({"a": 1}, {"b": 2}),
    "Or": lambda: Or({"a": 1}, {"b": 2}),
    "Nor": lambda: Nor({"a": 1}, {"b": 2}),
    "Not": lambda: Not({"a": {"$gt": 1}}),
    "Exists": lambda: Exists("a"),
    "Type": lambda: Type("a", "string"),
    "All": lambda: All("a", [1, 2]),
    "ElemMatch": lambda: ElemMatch("a", {"b": 1}),
    "Size": lambda: Size("a", 2),
    "Mod": lambda: Mod("a", 2, 0),
    "RegEx": lambda: RegEx("a", "x"),
    "Text": lambda: Text("word"),
    "BitsAllSet": lambda: BitsAllSet("a", 5),
    "Box": lambda: Box("a", [0.0, 0.0], [1.0, 1.0]),
    "Near": lambda: Near("a", 1.0, 2.0, max_distance=5),
    "Set": lambda: Set({"a": 1}),
    "Inc": lambda: Inc({"a": 1}),
    "Unset": lambda: Unset({"a": 1}),
    "Push": lambda: Push({"a": 1}),
    "AddToSet": lambda: AddToSet({"a": 1}),
}


def a_field_of(operator):
    return next(iter(vars(operator)))


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_setting_a_field_of_an_operator_is_refused(name):
    operator = SAMPLES[name]()
    field = a_field_of(operator)
    before = dict(operator)

    with pytest.raises(UsageError) as caught:
        setattr(operator, field, "changed")

    assert "cannot be changed" in str(caught.value)
    assert caught.value.beanie_hint
    assert dict(operator) == before


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_a_new_attribute_cannot_be_added_either(name):
    with pytest.raises(UsageError):
        SAMPLES[name]().extra = 1


@pytest.mark.parametrize("name", sorted(SAMPLES))
@pytest.mark.parametrize("make_copy", [copy.copy, copy.deepcopy])
def test_a_copy_is_an_operator_of_the_same_type(name, make_copy):
    operator = SAMPLES[name]()

    clone = make_copy(operator)

    assert type(clone) is type(operator)
    assert dict(clone) == dict(operator)
    with pytest.raises(UsageError):
        setattr(clone, a_field_of(clone), "changed")


def test_the_method_copy_of_an_operator_keeps_the_type():
    operator = And({"a": 1}, {"b": 2})

    assert type(operator.copy()) is And


def test_deepcopy_of_an_empty_or_does_not_raise():
    twin = copy.deepcopy(Or())

    assert type(twin) is Or


def test_deepcopy_of_a_nested_operator_copies_the_inner_values():
    operator = And(GT("a", 1), GT("a", 2))

    twin = copy.deepcopy(operator)

    assert type(twin) is And
    assert twin.query == operator.query
    assert twin.query is not operator.query


def test_the_copy_default_argument_is_not_shared():
    first = copy.deepcopy(GT("a", 1))
    second = copy.deepcopy(GT("a", 2))

    assert first.query != second.query
