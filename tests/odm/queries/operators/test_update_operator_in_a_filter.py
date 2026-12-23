"""An operator of an update (`Set`, `Inc`, `Push`) in the criteria of a find
is refused where the query is built, with a hint; before it went to the server
and came back as an `OperationFailure` ("unknown top level operator")."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.operators import GT, And, Inc, Nor, Not, Or, Push, Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class Item(Document):
    score: int = 0


@pytest.fixture
async def database():
    async with init(Item) as database:
        yield database


@pytest.mark.parametrize(
    "operator", [Set({"score": 1}), Inc({"score": 1}), Push({"score": 1})]
)
@pytest.mark.parametrize("call", ["find", "find_one", "find_many"])
def test_an_update_operator_in_a_filter_is_refused_at_the_call(
    database, operator, call
):
    with pytest.raises(QueryError) as caught:
        getattr(Item, call)(operator)

    assert "update" in str(caught.value)
    assert caught.value.beanie_hint
    assert type(operator).__name__ in str(caught.value)


WRAPPERS = {
    "And": lambda operator: And(GT("score", 1), operator),
    "Or": lambda operator: Or(operator, GT("score", 1)),
    "Nor": lambda operator: Nor(GT("score", 1), operator),
    "Not": lambda operator: Not(operator),
    "nested": lambda operator: And(
        GT("score", 1), Or(GT("score", 5), operator)
    ),
    "ampersand": lambda operator: GT("score", 1) & operator,
    "bar": lambda operator: GT("score", 1) | operator,
}


@pytest.mark.parametrize("wrapper", list(WRAPPERS))
@pytest.mark.parametrize("call", ["find", "find_one", "find_many"])
def test_an_update_operator_inside_a_logical_operator_is_refused_too(
    database, wrapper, call
):
    operator = Set({"score": 1})

    with pytest.raises(QueryError) as caught:
        getattr(Item, call)(WRAPPERS[wrapper](operator))

    assert "Set is an operator of an update" in str(caught.value)
    assert "update(" in caught.value.beanie_hint


def test_a_logical_operator_of_filter_operators_is_still_accepted(database):
    assert (
        Item.find(
            And(GT("score", 1), Or(GT("score", 5), Not(GT("score", 9))))
        )
        is not None
    )


def test_a_filter_operator_is_still_accepted(database):
    assert Item.find(GT("score", 1)) is not None
