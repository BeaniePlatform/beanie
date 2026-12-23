"""The logical operators `And`, `Or`, `Nor` and `Not`: what they compile to,
what they select and what they refuse (docs/odm/operators.md, docs/odm/
find.md "Operators with no operand")."""

import pytest

from beanie import Document
from beanie.exceptions import BeanieError, QueryError
from beanie.operators import And, Expr, Nor, Not, Or
from tests.support.database import init

pytestmark = pytest.mark.feature


class Item(Document):
    name: str
    price: int = 0
    stock: int = 0


class Basket(Document):
    width: int = 0
    height: int = 0


@pytest.fixture
async def database():
    async with init(Item, Basket) as database:
        yield database


async def add_items() -> None:
    await Item.insert_many(
        [
            Item(name="a", price=1, stock=5),
            Item(name="b", price=2, stock=1),
            Item(name="c", price=3, stock=9),
            Item(name="d", price=3, stock=2),
        ]
    )


def names(items):
    return sorted(item.name for item in items)


async def test_not_selects_the_complement(database):
    await add_items()

    q = Not(Item.price == 1)
    assert q == {"price": {"$not": {"$eq": 1}}}
    assert names(await Item.find(q).to_list()) == ["b", "c", "d"]

    # only the document with price 3 and stock 9 is excluded
    q = Not(And(Item.price == 3, Item.stock == 9))
    assert names(await Item.find(q).to_list()) == ["a", "b", "d"]


def test_nor_wraps_every_operand(database):
    q = Nor(Item.price == 1)
    assert q == {"$nor": [{"price": 1}]}

    q = Nor(Item.price == 1, Item.stock > 3)
    assert q == {"$nor": [{"price": 1}, {"stock": {"$gt": 3}}]}


def test_or_returns_one_operand_as_is_and_wraps_two(database):
    q = Or(Item.price == 1)
    assert q == {"price": 1}

    q = Or(Item.price == 1, Item.stock > 3)
    assert q == {"$or": [{"price": 1}, {"stock": {"$gt": 3}}]}


def test_not_rejects_a_bare_bool_when_built(database):
    with pytest.raises(TypeError, match="Not"):
        Not(False)


def test_a_single_bare_bool_is_not_a_query(database):
    with pytest.raises(TypeError, match="Or"):
        Or(True).query


def test_not_or_builds_nor(database):
    q = Not(Or(Item.price == 1, Item.price == 2))
    assert q == {"$nor": [{"price": 1}, {"price": 2}]}


def test_not_or_with_one_operand_builds_nor_of_it(database):
    assert Not(Or(Item.price == 1)) == {"$nor": [{"price": 1}]}


def test_not_and_builds_nor_of_and(database):
    q = Not(And(Item.price == 1, Item.stock > 3))
    assert q == {"$nor": [{"$and": [{"price": 1}, {"stock": {"$gt": 3}}]}]}


def test_not_and_with_one_operand_builds_nor_of_it(database):
    assert Not(And(Item.price == 1)) == {"$nor": [{"price": 1}]}


def test_not_expr_builds_expr_not(database):
    q = Not(Expr({"$gt": ["$a", "$b"]}))
    assert q == {"$expr": {"$not": {"$gt": ["$a", "$b"]}}}


def test_not_with_dict_forms_of_the_same_operators(database):
    assert Not({"$or": [{"a": 1}, {"b": 2}]}) == {"$nor": [{"a": 1}, {"b": 2}]}
    assert Not({"$and": [{"a": 1}, {"b": 2}]}) == {
        "$nor": [{"$and": [{"a": 1}, {"b": 2}]}]
    }
    assert Not({"$expr": {"$eq": ["$a", 1]}}) == {
        "$expr": {"$not": {"$eq": ["$a", 1]}}
    }


@pytest.mark.parametrize(
    "operand",
    [
        Nor({"a": 1}),
        {"$nor": [{"a": 1}]},
        {"$text": {"$search": "x"}},
    ],
)
def test_not_unsupported_operator_raises_invalid_query_with_hint(
    operand, database
):
    with pytest.raises(QueryError, match="Not"):
        Not(operand).query


def test_not_with_two_keys_raises_invalid_query(database):
    with pytest.raises(QueryError, match="one"):
        Not({"a": 1, "b": 2}).query


def test_not_with_empty_dict_raises_invalid_query(database):
    with pytest.raises(QueryError, match="Not"):
        Not({}).query


def test_not_with_empty_operator_body_raises_invalid_query(database):
    with pytest.raises(QueryError, match="Not"):
        Not({"price": {}}).query


def test_nor_without_operands_raises_invalid_query(database):
    with pytest.raises(QueryError, match="Nor"):
        Nor().query


@pytest.mark.parametrize("operands", [(True,), (False,), ({"a": 1}, True)])
def test_nor_with_a_bool_raises_a_query_error_before_sending(
    operands, database
):
    # decision of Roman odm-21: as Not, Or and And, the client refuses a bool
    with pytest.raises(QueryError, match=r"Nor.*bool"):
        Nor(*operands).query


def test_and_or_without_operands_raise_invalid_query(database):
    with pytest.raises(QueryError):
        And().query
    with pytest.raises(QueryError):
        Or().query


def test_not_of_a_field_operator_and_of_a_plain_dict_value(database):
    assert Not({"price": {"$lt": 10}}) == {"price": {"$not": {"$lt": 10}}}
    assert Not({"a": {"b": 1}}) == {"a": {"$not": {"$eq": {"b": 1}}}}


def operand():
    return Basket.width == 1


BOOL_CASES = [
    pytest.param(lambda op: op(True), id="one-bool"),
    pytest.param(lambda op: op(operand(), True), id="bool-last"),
    pytest.param(lambda op: op(False, operand()), id="bool-first"),
    pytest.param(
        lambda op: op(operand(), operand(), True), id="bool-of-three"
    ),
]
OTHER_CASES = [
    pytest.param(lambda op: op(operand(), 5), id="int"),
    pytest.param(lambda op: op(operand(), "x"), id="str"),
    pytest.param(lambda op: op(operand(), None), id="none"),
]


@pytest.mark.parametrize("op", [And, Or, Nor])
@pytest.mark.parametrize("build", BOOL_CASES)
def test_a_bool_among_the_operands_is_refused(op, build, database):
    with pytest.raises(QueryError, match="got a bool") as caught:
        build(op).query
    assert isinstance(caught.value, BeanieError)
    assert op.__name__ in str(caught.value)
    assert "Product.price < 10" in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("op", [And, Or, Nor])
@pytest.mark.parametrize("build", OTHER_CASES)
def test_an_operand_that_is_not_a_query_is_refused(op, build, database):
    with pytest.raises(QueryError, match=r"got (int|str|NoneType)") as caught:
        build(op).query
    assert op.__name__ in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("op", [And, Or, Nor])
def test_no_operand_is_refused(op, database):
    with pytest.raises(QueryError, match="at least one query expression"):
        op().query


@pytest.mark.parametrize("inner", [And, Or, Nor])
def test_the_branches_of_not_are_checked_too(inner, database):
    with pytest.raises(QueryError, match="got a bool"):
        Not(inner(operand(), True)).query
    with pytest.raises(QueryError, match="at least one query expression"):
        Not(inner()).query


def test_good_operands_build_the_same_queries_as_before(database):
    assert Or(operand(), Basket.height == 2).query == {
        "$or": [{"width": 1}, {"height": 2}]
    }
    assert And(operand()).query == {"width": 1}
    assert Nor(operand(), {"height": 2}).query == {
        "$nor": [{"width": 1}, {"height": 2}]
    }
    assert Or(And(operand(), Basket.height == 2), {"width": 3}).query == {
        "$or": [{"$and": [{"width": 1}, {"height": 2}]}, {"width": 3}]
    }
