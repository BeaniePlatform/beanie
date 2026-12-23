"""`matched()`, `each()` and `where()` are functions on a field reference:
`matched(Order.cards).number` is `cards.$.number`, `each(...)` is `$[]`,
`where(..., "c")` is `$[c]`; no field name is reserved, and find and update
use the same path (docs/odm/update.md, "Elements of a list")."""

import pytest
from pydantic import BaseModel

import beanie.fields
from beanie import Document
from beanie.exceptions import UnknownFieldError, UpdateError, UsageError
from beanie.fields import FieldRef, each, matched, where
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class Card(BaseModel):
    number: int = 0
    where: str = ""  # a user field with the name of a helper still works
    matched: int = 0
    each: int = 0


class Wallet(Document):
    cards: list[Card] = []
    names: list[str] = []
    grid: list[list[Card]] = []
    label: str = ""


@pytest.fixture
async def database():
    async with init(Wallet) as database:
        yield database


def test_matched_is_the_positional_dollar(database):
    assert str(matched(Wallet.cards).number) == "cards.$.number"
    assert str(matched(Wallet.names)) == "names.$"


def test_each_is_dollar_brackets(database):
    assert str(each(Wallet.cards).number) == "cards.$[].number"


def test_where_is_a_named_dollar_bracket(database):
    assert str(where(Wallet.cards, "c").number) == "cards.$[c].number"


def test_two_helpers_in_one_path(database):
    path = where(where(Wallet.grid, "r"), "c").number
    assert str(path) == "grid.$[r].$[c].number"
    assert str(each(each(Wallet.grid)).number) == "grid.$[].$[].number"


def test_a_helper_and_a_position_mix(database):
    assert str(Wallet.grid[0]) == "grid.0"
    assert str(each(Wallet.grid)[1].number) == "grid.$[].1.number"


def test_a_field_with_the_name_of_a_helper_is_still_a_field(database):
    assert str(Wallet.cards[0].where) == "cards.0.where"
    assert str(matched(Wallet.cards).matched) == "cards.$.matched"
    assert str(each(Wallet.cards).each) == "cards.$[].each"
    assert str(where(Wallet.cards, "c").where) == "cards.$[c].where"


def test_a_helper_is_refused_on_what_is_not_a_list(database):
    with pytest.raises(UnknownFieldError) as caught:
        matched(Wallet.label)
    assert caught.value.beanie_hint
    with pytest.raises(UnknownFieldError):
        each(Wallet.cards[0].number)


def test_a_name_that_mongo_cannot_use_is_refused_with_a_hint(database):
    for bad in ["", "C", "1c", "c-d", "c.d", "c d", "$c"]:
        with pytest.raises(UsageError) as caught:
            where(Wallet.cards, bad)
        assert caught.value.beanie_hint
    with pytest.raises(UsageError):
        where(Wallet.cards, 5)


def test_a_helper_refuses_what_is_not_a_reference(database):
    for helper in (matched, each):
        with pytest.raises(UsageError) as caught:
            helper(5)
        assert caught.value.beanie_hint
    with pytest.raises(UsageError):
        where("cards", "c")


def test_the_helpers_are_public_in_beanie_fields():
    for name in ("matched", "each", "where"):
        assert name in beanie.fields.__all__


async def test_find_and_update_use_the_same_path(database):
    await Wallet(
        cards=[Card(number=1), Card(number=2), Card(number=3)]
    ).insert()
    await Wallet.find_one(Wallet.cards.number == 2).update(
        Set({matched(Wallet.cards).number: 20})
    )
    again = await Wallet.find_one()
    assert [c.number for c in again.cards] == [1, 20, 3]


async def test_each_changes_every_element(database):
    await Wallet(cards=[Card(number=1), Card(number=2)]).insert()
    await Wallet.find_one().update(Set({each(Wallet.cards).number: 7}))
    again = await Wallet.find_one()
    assert [c.number for c in again.cards] == [7, 7]


async def test_where_changes_the_elements_the_filter_names(database):
    await Wallet(
        cards=[Card(number=1), Card(number=5), Card(number=9)]
    ).insert()
    await Wallet.find_one().update(
        Set({where(Wallet.cards, "c").number: 0}),
        array_filters=[{"c.number": {"$gt": 4}}],
    )
    again = await Wallet.find_one()
    assert [c.number for c in again.cards] == [1, 0, 0]


async def test_a_name_without_an_array_filter_is_refused_before_the_request(
    database,
):
    await Wallet(cards=[Card(number=1)]).insert()
    with pytest.raises(UpdateError) as caught:
        await Wallet.find_one().update(
            Set({where(Wallet.cards, "c").number: 0})
        )
    assert "c" in str(caught.value)
    assert caught.value.beanie_hint
    with pytest.raises(UpdateError):
        await Wallet.find_one().update(
            Set({where(Wallet.cards, "c").number: 0}),
            array_filters=[{"d.number": 1}],
        )


def test_the_reference_stays_a_field_reference(database):
    assert isinstance(matched(Wallet.cards).number, FieldRef)
    assert isinstance(each(Wallet.cards), FieldRef)
