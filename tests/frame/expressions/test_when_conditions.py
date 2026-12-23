"""The condition of `agg.When` is a comparison or a filter written like the one
of `find()`: `$and`, `$or`, `$in`, `$exists`, `$regex` with `$options`, `$not`.
A condition that cannot be one is refused when it is written (docs/frame/
errors.md "Your own operators", docs/frame/when.md)."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Customer(Document):
    name: str
    tier: str = "none"
    spent: float = 0.0
    coupon: str | None = None


@pytest.fixture
async def customers():
    async with init(Customer) as database:
        await Customer.get_pymongo_collection().insert_many(
            [
                {
                    "name": "Alice",
                    "tier": "gold",
                    "spent": 10.0,
                    "coupon": "X",
                },
                {"name": "bob", "tier": "silver", "spent": 5.0},
                {
                    "name": "Carol",
                    "tier": "gold",
                    "spent": 20.0,
                    "coupon": None,
                },
                {
                    "name": "dave",
                    "tier": "bronze",
                    "spent": 1.0,
                    "coupon": "Y",
                },
            ]
        )
        yield database


async def flags(condition) -> dict[str, str]:
    rows = await (
        Frame(Customer)
        .with_columns(flag=agg.When(condition, "yes", "no"))
        .to_list()
    )
    return {row["name"]: row["flag"] for row in rows}


@pytest.mark.usefixtures("customers")
async def test_and_holds_when_every_part_holds():
    condition = {"$and": [{"tier": "gold"}, {"spent": {"$gt": 15}}]}
    assert await flags(condition) == {
        "Alice": "no",
        "bob": "no",
        "Carol": "yes",
        "dave": "no",
    }


@pytest.mark.usefixtures("customers")
async def test_or_holds_when_one_part_holds():
    condition = {"$or": [{"tier": "silver"}, {"spent": {"$lt": 2}}]}
    assert await flags(condition) == {
        "Alice": "no",
        "bob": "yes",
        "Carol": "no",
        "dave": "yes",
    }


@pytest.mark.usefixtures("customers")
async def test_in_holds_for_a_listed_value():
    assert await flags({"tier": {"$in": ["silver", "bronze"]}}) == {
        "Alice": "no",
        "bob": "yes",
        "Carol": "no",
        "dave": "yes",
    }


@pytest.mark.usefixtures("customers")
async def test_exists_true_holds_for_a_stored_value_and_a_stored_null():
    assert await flags({"coupon": {"$exists": True}}) == {
        "Alice": "yes",
        "bob": "no",
        "Carol": "yes",
        "dave": "yes",
    }


@pytest.mark.usefixtures("customers")
async def test_exists_false_holds_only_for_a_missing_field():
    assert await flags({"coupon": {"$exists": False}}) == {
        "Alice": "no",
        "bob": "yes",
        "Carol": "no",
        "dave": "no",
    }


@pytest.mark.usefixtures("customers")
async def test_regex_matches_the_text_and_options_make_it_ignore_case():
    assert await flags({"name": {"$regex": "^[a-c]"}}) == {
        "Alice": "no",
        "bob": "yes",
        "Carol": "no",
        "dave": "no",
    }
    assert await flags({"name": {"$regex": "^[a-c]", "$options": "i"}}) == {
        "Alice": "yes",
        "bob": "yes",
        "Carol": "yes",
        "dave": "no",
    }


@pytest.mark.usefixtures("customers")
async def test_not_turns_one_operator_and_a_group_of_operators_round():
    assert await flags({"spent": {"$not": {"$gt": 5}}}) == {
        "Alice": "no",
        "bob": "yes",
        "Carol": "no",
        "dave": "yes",
    }
    assert await flags({"spent": {"$not": {"$gt": 2, "$lt": 15}}}) == {
        "Alice": "no",
        "bob": "no",
        "Carol": "yes",
        "dave": "yes",
    }


def test_a_condition_that_is_neither_a_comparison_nor_a_filter_is_refused():
    for condition in (3, {}, None):
        with pytest.raises(QueryError) as caught:
            agg.When(condition, 1, 2)
        assert str(caught.value) == (
            "a condition is a comparison or a non-empty filter"
        )
        assert caught.value.beanie_hint == (
            "Pass a comparison such as Order.price > 5, or a filter dict "
            "with at least one key."
        )


def test_a_top_level_operator_other_than_and_or_is_refused():
    with pytest.raises(QueryError) as caught:
        agg.When({"$text": {"$search": "a"}}, 1, 2)
    assert str(caught.value) == (
        "the operator $text cannot be used in a condition"
    )
    assert caught.value.beanie_hint == (
        "Use a comparison of a field, or $and / $or around comparisons."
    )


@pytest.mark.parametrize(
    "condition",
    [{"name": {"$options": "i"}}, {"name": {"$gt": "a", "$options": "i"}}],
    ids=["alone", "next to a comparison"],
)
def test_options_without_a_regex_are_refused(condition):
    with pytest.raises(QueryError) as caught:
        agg.When(condition, 1, 2)
    assert str(caught.value) == (
        "$options needs $regex in the same condition, for example "
        "{'$regex': '^a', '$options': 'i'}"
    )
    assert caught.value.beanie_hint == (
        "Add $regex next to $options, for example "
        "{'$regex': '^a', '$options': 'i'}."
    )


def test_an_operator_of_the_filter_language_that_has_no_form_here_is_refused():
    with pytest.raises(QueryError) as caught:
        agg.When({"spent": {"$mod": [2, 1]}}, 1, 2)
    assert str(caught.value) == (
        "the operator $mod cannot be used in a condition"
    )
    assert caught.value.beanie_hint == (
        "Use one of $eq, $ne, $gt, $gte, $lt, $lte, $in, $nin, $exists, "
        "$regex or $not on the field; put $and and $or at the top of the "
        "filter."
    )
