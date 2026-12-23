"""A window value used as the input of an accumulator, or inside another window,
is refused when it is written (docs/frame/errors.md "A window inside another
window"). Its text used to go to the server as a stage that fails there."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import BeanieObjectId
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class FrameProduct(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


@pytest.fixture
async def database():
    async with init(FrameProduct) as database:
        yield database


def window():
    return agg.Sum(FrameProduct.price).over(window="all")


@pytest.mark.parametrize(
    "build",
    [
        lambda w: agg.Sum(w),
        lambda w: agg.Avg(w),
        lambda w: agg.Min(w),
        lambda w: agg.Max(w),
        lambda w: agg.First(w),
        lambda w: agg.Last(w),
        lambda w: agg.Push(w),
        lambda w: agg.AddToSet(w),
        lambda w: agg.Std(w),
        lambda w: agg.StdPop(w),
        lambda w: agg.CountDistinct(w),
        lambda w: agg.Median(w),
        lambda w: agg.Quantile(w, 0.5),
        lambda w: agg.Cov(w, "price"),
        lambda w: agg.Cov("price", w),
        lambda w: agg.CovPop(w, "price"),
        lambda w: agg.Corr(w, "price"),
        lambda w: agg.Shift(w, -1),
        lambda w: agg.ExpMovingAvg(w, alpha=0.5),
        lambda w: agg.Size(w),
        lambda w: agg.ArraySum(w),
    ],
)
def test_a_window_as_the_input_is_refused(database, build):
    with pytest.raises(QueryError, match="with_columns"):
        build(window())


def test_a_window_inside_a_window_as_the_input_of_the_accumulator_is_refused(
    database,
):
    with pytest.raises(QueryError, match="with_columns"):
        Frame(FrameProduct).with_columns(
            x=agg.Sum(window()).over(window="all")
        )


def test_a_field_and_an_expression_are_still_inputs(database):
    assert agg.Sum("price").compile() == {"$sum": "$price"}
    expression = agg.Col("price") * 2
    assert agg.Sum(expression).compile() == {
        "$sum": {"$multiply": ["$price", 2]}
    }
