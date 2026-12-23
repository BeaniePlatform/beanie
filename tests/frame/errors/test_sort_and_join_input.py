"""Wrong `sort` and `join` input is refused with a QueryError instead of building
a pipeline that does something else (docs/frame/errors.md)."""

import pytest
from pymongo import DESCENDING

from beanie import Document
from beanie.exceptions import (
    BeanieError,
    CollectionNotInitializedError,
    QueryError,
)
from beanie.fields import BeanieObjectId
from beanie.queries import SortDirection
from tests.support.database import init

pytestmark = pytest.mark.feature


class FrameSupplier(Document):
    name: str


class FrameProduct(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


class NeverInitedModel(Document):
    value: int = 0


@pytest.fixture
async def database():
    async with init(FrameSupplier, FrameProduct) as database:
        yield database


def frame():
    return FrameProduct.find().frame()


@pytest.mark.parametrize("how", ["right", "outer", "LEFT", "lefft", "", None])
def test_join_refuses_a_how_it_does_not_know(database, how):
    with pytest.raises(QueryError) as error:
        frame().join(FrameSupplier, left_on="supplier_id", how=how)
    message = str(error.value)
    assert "how" in message
    assert "inner" in message
    assert "left" in message


@pytest.mark.parametrize("how", ["inner", "left"])
def test_join_still_takes_inner_and_left(database, how):
    stages = (
        frame()
        .join(FrameSupplier, left_on="supplier_id", how=how)
        .get_aggregation_pipeline()
    )
    assert stages[1]["$unwind"]["preserveNullAndEmptyArrays"] is (
        how == "left"
    )


def test_sort_needs_a_field(database):
    with pytest.raises(QueryError, match="at least one"):
        frame().sort()


@pytest.mark.parametrize("bad", [5, None, 1.5, object()])
def test_sort_refuses_what_is_not_a_field(database, bad):
    with pytest.raises(QueryError, match="sort"):
        frame().sort(bad)


@pytest.mark.parametrize(
    "bad", [("price", 0), ("price", "up"), ("price", 2), ("price",)]
)
def test_sort_refuses_a_bad_direction(database, bad):
    with pytest.raises(QueryError, match="sort"):
        frame().sort(bad)


@pytest.mark.parametrize(
    "good, expected",
    [
        ("price", {"price": 1}),
        ("+price", {"price": 1}),
        ("-price", {"price": -1}),
        (("price", 1), {"price": 1}),
        (("price", -1), {"price": -1}),
        (("price", SortDirection.DESCENDING), {"price": -1}),
        (("price", DESCENDING), {"price": -1}),
    ],
)
def test_every_form_of_a_sort_still_works(database, good, expected):
    assert frame().sort(good).get_aggregation_pipeline() == [
        {"$sort": expected}
    ]


def test_a_sort_by_a_model_field_still_works(database):
    stages = frame().sort(FrameProduct.price).get_aggregation_pipeline()
    assert stages == [{"$sort": {"price": 1}}]
    stages = frame().sort(-FrameProduct.price).get_aggregation_pipeline()
    assert stages == [{"$sort": {"price": -1}}]


def test_sort_takes_several_fields_in_order(database):
    stages = frame().sort("-price", "name").get_aggregation_pipeline()
    assert list(stages[0]["$sort"].items()) == [("price", -1), ("name", 1)]


def test_lookup_of_a_model_that_is_not_initialized_is_a_beanie_error(database):
    # get_collection_name() of such a model already raises; this pins it
    with pytest.raises(CollectionNotInitializedError) as error:
        frame().lookup(NeverInitedModel, left_on="supplier_id")
    assert isinstance(error.value, BeanieError)


def test_join_of_a_model_that_is_not_initialized_is_a_beanie_error(database):
    with pytest.raises(CollectionNotInitializedError):
        frame().join(NeverInitedModel, left_on="supplier_id")
