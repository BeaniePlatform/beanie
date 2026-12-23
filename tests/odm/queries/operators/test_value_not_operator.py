"""A value is not an operator (docs/odm/find.md): a dict that has a top-level
`$` key is refused as the value of a comparison, with the way out in the text,
and a dict without one is a value. Around `Not`, `Nor`, `Or`, `And` and `All`
such a dict never runs as an operator."""

from operator import eq

import pytest

from beanie import Document, agg
from beanie.exceptions import BeanieError, OperatorValueError, QueryError
from beanie.operators import All, And, Eq, Nor, Not, Or
from tests.support.database import init

pytestmark = pytest.mark.feature

TEXT = [{"$ne": "wrong"}, {"$regex": ".*"}, {"$exists": True}]
_FUNCTION = {
    "$function": {"body": "function(){ return 1; }", "args": [], "lang": "js"}
}


class Row(Document):
    name: str
    token: str
    level: int = 1
    tags: list[str] = []


@pytest.fixture
async def database():
    async with init(Row) as database:
        yield database


@pytest.fixture
async def rows(database):
    await Row(name="a", token="right", level=5, tags=["x", "y"]).insert()
    await Row(name="b", token="other", level=6, tags=["z"]).insert()


async def _refused_or_empty(call):
    try:
        result = await call()
    except BeanieError:
        return
    assert not result, f"an operator ran: {result!r}"


@pytest.mark.parametrize(
    "value",
    [
        {"$ne": "x"},
        {"a": 1, "$ne": 2},
        {"$ne": 1, "a": 2},
        {"$and": []},
        {"a": 1, "b": 2, "$where": "1"},
    ],
)
def test_a_dict_with_any_top_level_dollar_key_is_refused(value, database):
    with pytest.raises(OperatorValueError):
        eq(Row.token, value)
    with pytest.raises(OperatorValueError):
        Eq(Row.token, value)


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"a": 1},
        {"a": {"$ne": 1}},
        {"a": {"$in": [1]}},
        {"nested": {"$x": 1}},
    ],
)
def test_a_dict_without_a_top_level_dollar_key_is_a_value(value, database):
    assert eq(Row.token, value).query == {"token": value}
    assert Eq(Row.token, value).query == {"token": value}


@pytest.mark.parametrize("value", ["$ne", 5, None, ["$ne"], [{"$ne": 1}]])
def test_other_values_are_values(value, database):
    assert eq(Row.token, value).query == {"token": value}


def test_the_error_is_a_beanie_query_error_that_names_the_way_out(database):
    with pytest.raises(OperatorValueError) as caught:
        eq(Row.token, {"$ne": "x"})
    error = caught.value
    assert isinstance(error, QueryError)
    assert isinstance(error, BeanieError)
    text = str(error)
    assert "token" in text
    assert "operator" in text
    assert "NE" in text
    assert "find({...})" in text


def test_a_long_value_does_not_swell_the_text(database):
    value = {"$ne": "x" * 5000}
    with pytest.raises(OperatorValueError) as caught:
        eq(Row.token, value)
    assert len(str(caught.value)) < 600


def test_an_element_of_all_is_checked(database):
    assert All(Row.tags, ["a", {"b": 1}]).query == {
        "tags": {"$all": ["a", {"b": 1}]}
    }
    with pytest.raises(OperatorValueError, match="ElemMatch"):
        All(Row.tags, [{"$elemMatch": {"$gt": 1}}])
    with pytest.raises(OperatorValueError):
        All(Row.tags, ["a", {"x": 1, "$elemMatch": {}}])


def test_an_expression_operand(database):
    # a text with a dollar sign is a value (like agg.Concat and agg.Lit)
    expression = agg.Abs(Row.level) == "$level"
    assert expression.expr == {
        "$eq": [{"$abs": "$level"}, {"$literal": "$level"}]
    }
    # a dict with a dollar key is refused
    with pytest.raises(OperatorValueError, match="agg"):
        eq(agg.Abs(Row.level), {"$toInt": "$level"})
    # a dict without one is a value
    plain = agg.Abs(Row.level) == {"a": 1}
    assert plain.expr == {"$eq": [{"$abs": "$level"}, {"a": 1}]}


def test_the_text_names_the_keys_and_does_not_show_the_value(database):
    # the value comes from a caller and may be long or hold data
    with pytest.raises(OperatorValueError) as caught:
        eq(Row.token, {"$ne": "SECRET-VALUE", "a": "OTHER-DATA"})
    text = str(caught.value)
    assert "$ne" in text
    assert "SECRET-VALUE" not in text
    assert "OTHER-DATA" not in text


def test_an_element_of_all_is_checked_also_when_values_is_a_dict(database):
    with pytest.raises(OperatorValueError):
        All(Row.tags, {"$elemMatch": {"$gt": 1}})


def test_a_long_key_is_cut_in_the_text(database):
    with pytest.raises(OperatorValueError) as caught:
        eq(Row.token, {"$" + "k" * 5000: 1})
    assert len(str(caught.value)) < 500
    assert "..." in str(caught.value)


@pytest.mark.parametrize("payload", TEXT)
async def test_not_of_an_injected_comparison(rows, payload, database):
    # Not(token == {"$ne": "wrong"}) keeps the operator inside $not
    try:
        found = await Row.find(Not(Row.token == payload)).to_list()
    except BeanieError:
        return
    # a literal comparison "token is not this document" matches both rows;
    # the executed operator would select by the operator
    assert {r.name for r in found} == {"a", "b"}


@pytest.mark.parametrize("payload", TEXT)
async def test_nor_and_or_around_an_injected_comparison(
    rows, payload, database
):
    await _refused_or_empty(
        lambda: Row.find(
            And(Row.name == "a", Or(Row.token == payload, Row.name == "zz"))
        ).to_list()
    )
    try:
        found = await Row.find(Nor(Row.token == payload)).to_list()
    except BeanieError:
        return
    assert {r.name for r in found} == {"a", "b"}


@pytest.mark.parametrize(
    "payload", [{"$elemMatch": {"$ne": "zzz"}}, {"$elemMatch": {"$gt": ""}}]
)
async def test_all_with_an_elem_match_in_the_values(rows, payload, database):
    await _refused_or_empty(
        lambda: Row.find(All(Row.tags, [payload])).to_list()
    )


@pytest.mark.parametrize(
    "operand",
    ["$level", {"$toInt": "$level"}, _FUNCTION],
    ids=["field-text", "operator", "function-js"],
)
async def test_an_expression_operand_in_a_find_filter(rows, operand, database):
    await _refused_or_empty(
        lambda: Row.find(agg.Abs(Row.level) == operand).to_list()
    )
