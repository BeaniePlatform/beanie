"""BEANI-2345 stage 1: the two matchers of collection names, `Name` and
`Prefix`, and the order of `Mode` (rows 2 A of the demo, 1034 A). A matcher is
a small typed object: no star, no question mark, no text with a dialect. The
wire form (the config file, the database) is `{"name": ...}` and
`{"prefix": ...}`."""

import pytest
from pydantic import TypeAdapter, ValidationError

from beanie._modes import Mode
from beanie._rights_patterns import Name, Prefix

pytestmark = pytest.mark.unit

WIRE = TypeAdapter(Name | Prefix)


def test_a_name_matches_that_collection_only():
    assert Name("Customer").matches("Customer")
    assert not Name("Customer").matches("customer")
    assert not Name("Customer").matches("CustomerNote")
    assert not Name("Customer").matches("Custom")


def test_a_prefix_matches_every_collection_that_starts_with_it():
    assert Prefix("Order").matches("Order")
    assert Prefix("Order").matches("OrderLine")
    assert not Prefix("Order").matches("Ord")
    assert not Prefix("Order").matches("MyOrder")
    assert not Prefix("Order").matches("order_lines")


@pytest.mark.parametrize("star", ["a*", "*", "a?", "[ab]"])
def test_a_star_or_question_mark_is_part_of_the_name(star):
    # no dialect: the characters stand for themselves
    assert Name(star).matches(star)
    assert not Name(star).matches("ab")
    assert Prefix(star).matches(star + "tail")
    assert not Prefix(star).matches("abtail")


def test_a_prefix_covers_the_names_and_prefixes_inside_it():
    assert Prefix("Order").covers(Name("OrderLine"))
    assert Prefix("Order").covers(Name("Order"))
    assert Prefix("Order").covers(Prefix("OrderL"))
    assert Prefix("Order").covers(Prefix("Order"))


def test_a_prefix_does_not_cover_what_reaches_outside_it():
    assert not Prefix("Order").covers(Name("Customer"))
    assert not Prefix("OrderL").covers(Prefix("Order"))
    assert not Prefix("Order").covers(Prefix("Or"))


def test_a_name_covers_itself_and_nothing_wider():
    assert Name("Order").covers(Name("Order"))
    assert not Name("Order").covers(Name("OrderLine"))
    assert not Name("Order").covers(Prefix("Order"))


@pytest.mark.parametrize("matcher", [Name, Prefix])
def test_an_empty_text_is_refused(matcher):
    # an empty prefix would match every collection, a star by another name
    with pytest.raises(ValidationError):
        matcher("")


def test_matchers_are_values_that_can_be_kept_in_a_set():
    assert {Name("a"), Name("a"), Prefix("a")} == {Name("a"), Prefix("a")}
    assert Name("a") != Prefix("a")


def test_the_wire_form_is_one_key_for_each_kind():
    assert WIRE.dump_python(Name("Customer")) == {"name": "Customer"}
    assert WIRE.dump_python(Prefix("Order")) == {"prefix": "Order"}
    assert WIRE.validate_python({"name": "Customer"}) == Name("Customer")
    assert WIRE.validate_python({"prefix": "Order"}) == Prefix("Order")


@pytest.mark.parametrize(
    "bad",
    [
        "Customer",
        "Order*",
        {"glob": "Order*"},
        {"name": "A", "prefix": "B"},
        {"name": ""},
        {},
    ],
)
def test_nothing_but_the_two_wire_forms_is_read(bad):
    with pytest.raises(ValidationError):
        WIRE.validate_python(bad)


def test_the_modes_are_ordered_from_the_least_to_the_most():
    assert Mode.READ_ONLY < Mode.NO_DELETE < Mode.FULL
    assert Mode.FULL > Mode.NO_DELETE > Mode.READ_ONLY
    assert Mode.NO_DELETE <= Mode.NO_DELETE <= Mode.FULL
    assert Mode.FULL >= Mode.FULL >= Mode.READ_ONLY
    assert not Mode.FULL < Mode.READ_ONLY
    assert not Mode.READ_ONLY >= Mode.NO_DELETE


def test_the_lowest_and_the_highest_mode_come_from_min_and_max():
    modes = [Mode.NO_DELETE, Mode.FULL, Mode.READ_ONLY]
    assert min(modes) is Mode.READ_ONLY
    assert max(modes) is Mode.FULL
    assert sorted(modes) == [Mode.READ_ONLY, Mode.NO_DELETE, Mode.FULL]


def test_prefix_meets_name_and_prefix():
    assert Prefix("Order").meets(Name("OrderLine"))
    assert not Prefix("Order").meets(Name("Customer"))
    assert Prefix("Order").meets(Prefix("OrderLine"))
    assert Prefix("OrderLine").meets(Prefix("Order"))
    assert not Prefix("Order").meets(Prefix("Invoice"))


def test_mode_comparisons_with_non_mode_return_not_implemented():
    for op in ("__lt__", "__le__", "__gt__", "__ge__"):
        assert getattr(Mode.READ_ONLY, op)("full") is NotImplemented
        assert getattr(Mode.READ_ONLY, op)(1) is NotImplemented
