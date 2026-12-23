"""What the steps of a group refuse at the call (docs/frame/analysis.md
"Analysis: buckets, pivot, windows, statistics", docs/frame/errors.md "Steps
that need arguments"): a quantile outside 0 to 1, a pivot over one field, a
facet without a branch."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    price: float = 0


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


def test_a_quantile_is_a_number_between_0_and_1(database):
    with pytest.raises(ValueError, match="between 0 and 1"):
        agg.Quantile(Product.price, 90)


def test_pivot_needs_two_different_fields(database):
    with pytest.raises(ValueError, match="different"):
        Product.find().frame().pivot(index=Product.name, on=Product.name)


def test_facet_needs_a_branch(database):
    with pytest.raises(ValueError, match="branch"):
        Product.find().frame().facet()


def test_an_accumulator_named_id_is_refused(database):
    with pytest.raises(QueryError, match="_id"):
        Frame(Product).group_by("name").agg(_id=agg.Count())


def test_a_default_of_bucket_with_auto_is_refused(database):
    with pytest.raises(QueryError, match="default"):
        Frame(Product).bucket("price", auto=2, default="x")


def test_a_default_of_bucket_with_boundaries_is_still_kept(database):
    frame = Frame(Product).bucket("price", boundaries=[0, 5], default="x")
    stage = frame.agg().get_aggregation_pipeline()[0]
    assert stage["$bucket"]["default"] == "x"
