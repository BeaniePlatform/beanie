"""The query operators, the accumulators and two Frame calls refuse an
argument of the wrong kind with a Beanie error and a hint, never with a bare
TypeError (docs/batteries/admin-data.md "Code instead of a pipeline": code
from a client is read before it runs)."""

import pytest

from beanie import Document, agg
from beanie.exceptions import BeanieError, QueryError
from beanie.operators import (
    GT,
    GTE,
    LT,
    LTE,
    NE,
    All,
    ElemMatch,
    Eq,
    Exists,
    In,
    NotIn,
    RegEx,
    Size,
)
from beanie.platform.explore._code import read_code
from tests.support.database import init

pytestmark = pytest.mark.unit

BAD_FIELDS = [[], {}, None, 5]


class Order(Document):
    status: str


@pytest.fixture
async def database():
    async with init(Order) as database:
        yield database


@pytest.mark.parametrize(
    "operator",
    [Eq, NE, GT, GTE, LT, LTE, In, NotIn],
    ids=lambda operator: operator.__name__,
)
@pytest.mark.parametrize("field", BAD_FIELDS, ids=repr)
def test_a_comparison_needs_a_field(operator, field):
    with pytest.raises(BeanieError) as caught:
        operator(field, [1])
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "build",
    [
        lambda field: Exists(field),
        lambda field: RegEx(field, "shipped"),
        lambda field: All(field, [1]),
        lambda field: ElemMatch(field, {"plan": 1}),
        lambda field: Size(field, 2),
    ],
    ids=["Exists", "RegEx", "All", "ElemMatch", "Size"],
)
@pytest.mark.parametrize("field", BAD_FIELDS, ids=repr)
def test_an_array_or_element_operator_needs_a_field(build, field):
    with pytest.raises(BeanieError) as caught:
        build(field)
    assert caught.value.beanie_hint


def test_a_field_by_name_still_works():
    assert Eq("plan", 1).query == {"plan": 1}
    assert Exists("plan").query == {"plan": {"$exists": True}}


@pytest.mark.parametrize("operator", [None, 5, ["$sum"]], ids=repr)
def test_op_needs_the_operator_as_text(operator):
    with pytest.raises(QueryError) as caught:
        agg.Op(operator, 1)
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "fractions", [None, "median", {}, [None], [{}], True], ids=repr
)
def test_quantile_needs_numbers(fractions):
    with pytest.raises(QueryError) as caught:
        agg.Quantile("amount", fractions)
    assert "q must be" in str(caught.value)


@pytest.mark.parametrize("name", [[], {}, (), 5, None], ids=repr)
def test_count_needs_a_text_name(name):
    code = f"frame('orders').count({name!r})"
    with pytest.raises(BeanieError) as caught:
        read_code(code, collection="orders")
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "source",
    ["col('plan') & col('amount')", "col('plan') | 5", "~col('flag')"],
)
def test_bit_operators_of_a_field_are_refused_with_a_hint(source):
    with pytest.raises(BeanieError) as caught:
        read_code(f"frame('orders').filter({source})", collection="orders")
    assert caught.value.beanie_hint


@pytest.mark.feature
@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(
    "combine",
    [
        lambda field: field & field,
        lambda field: field | 1,
        lambda field: ~field,
    ],
    ids=["and", "or", "invert"],
)
def test_a_field_of_a_model_refuses_and_or_invert(combine):
    with pytest.raises(QueryError) as caught:
        combine(Order.status)
    assert caught.value.beanie_hint
