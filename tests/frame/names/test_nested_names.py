"""A nested field that is not in the model raises QueryError in a Frame, with a
hint (docs/frame/errors.md "Names")."""

import datetime

import pytest
from pydantic import BaseModel

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import BeanieObjectId
from beanie.operators import And, Or
from tests.support.database import init

pytestmark = pytest.mark.feature


class FrameProduct(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


class FrameCustomer(BaseModel):
    country: str
    tier: str


class FrameItem(BaseModel):
    sku: str
    qty: int
    price: float


class FrameOrder(Document):
    customer: FrameCustomer
    items: list[FrameItem]
    placed: datetime.datetime | None = None


@pytest.fixture
async def database():
    async with init(FrameProduct, FrameOrder) as database:
        yield database


def frame():
    return FrameOrder.find().frame()


def bad():
    return FrameOrder.customer.countri


def test_the_error_names_the_path_and_gives_a_hint(database):
    with pytest.raises(QueryError) as caught:
        frame().group_by(bad())
    text = str(caught.value)
    assert "customer.countri" in text
    assert "country" in text
    assert "FrameCustomer" in text


CASES = {
    "group_by": lambda: frame().group_by(bad()),
    "group_by named": lambda: frame().group_by(c=bad()),
    "agg Sum": lambda: frame().group_by("customer").agg(t=agg.Sum(bad())),
    "agg Avg of items": lambda: (
        frame().group_by("customer").agg(t=agg.Avg(FrameOrder.items.nope))
    ),
    "agg Count distinct": lambda: (
        frame().group_by("customer").agg(t=agg.CountDistinct(bad()))
    ),
    "sort": lambda: frame().sort(bad()),
    "sort minus": lambda: frame().sort(-bad()),
    "select": lambda: frame().select(bad()),
    "select named": lambda: frame().select(c=bad()),
    "filter ==": lambda: frame().filter(bad() == "DE"),
    "filter >": lambda: frame().filter(bad() > "DE"),
    "filter And": lambda: frame().filter(And(bad() == "DE", FrameOrder.id)),
    "filter Or": lambda: frame().filter(Or(FrameOrder.id == 1, bad() == "x")),
    "with_columns ref": lambda: frame().with_columns(c=bad()),
    "with_columns arithmetic": lambda: frame().with_columns(c=bad() * 2),
    "with_columns window": lambda: frame().with_columns(
        c=agg.Sum("q").over(sort=bad(), window="running")
    ),
    "window partition": lambda: frame().with_columns(
        c=agg.Sum("q").over(partition_by=bad())
    ),
    "drop": lambda: frame().drop(bad()),
    "explode": lambda: frame().explode(FrameOrder.items.nope),
    "top": lambda: frame().top(bad()),
    "time_bucket by": lambda: frame().time_bucket(
        FrameOrder.placed, "day", by=(bad(),)
    ),
    "unique": lambda: frame().unique(bad()),
    "drop_nulls": lambda: frame().drop_nulls(bad()),
    "function": lambda: frame().with_columns(c=agg.Upper(bad())),
}


@pytest.mark.parametrize("make", CASES.values(), ids=CASES.keys())
def test_an_unknown_nested_name_raises(database, make):
    with pytest.raises(QueryError, match=r"countri|nope"):
        make()


KNOWN = {
    "group_by": lambda: (
        frame().group_by(FrameOrder.customer.country).agg(n=agg.Count())
    ),
    "agg": lambda: (
        frame()
        .group_by(FrameOrder.customer.country)
        .agg(n=agg.Sum(FrameOrder.items.qty))
    ),
    "sort": lambda: frame().sort(-FrameOrder.customer.tier),
    "filter": lambda: frame().filter(FrameOrder.customer.country == "DE"),
    "arithmetic": lambda: frame().with_columns(c=FrameOrder.items.price * 2),
    "string": lambda: frame().group_by("customer.country").agg(n=agg.Count()),
    "dict filter": lambda: frame().filter({"customer.country": "DE"}),
    "other model": lambda: (
        FrameProduct.find().frame().group_by("category").agg(n=agg.Count())
    ),
}


KNOWN_STAGES = {
    "group_by": [
        {
            "$group": {
                "_id": {"country": "$customer.country"},
                "n": {"$sum": 1},
            }
        },
        {"$project": {"_id": 0, "country": "$_id.country", "n": "$n"}},
    ],
    "agg": [
        {
            "$group": {
                "_id": {"country": "$customer.country"},
                "n": {"$sum": "$items.qty"},
            }
        },
        {"$project": {"_id": 0, "country": "$_id.country", "n": "$n"}},
    ],
    "sort": [{"$sort": {"customer.tier": -1}}],
    "filter": [{"$match": {"customer.country": "DE"}}],
    "arithmetic": [{"$set": {"c": {"$multiply": ["$items.price", 2]}}}],
    "string": [
        {
            "$group": {
                "_id": {"country": "$customer.country"},
                "n": {"$sum": 1},
            }
        },
        {"$project": {"_id": 0, "country": "$_id.country", "n": "$n"}},
    ],
    "dict filter": [{"$match": {"customer.country": "DE"}}],
    "other model": [
        {"$group": {"_id": {"category": "$category"}, "n": {"$sum": 1}}},
        {"$project": {"_id": 0, "category": "$_id.category", "n": "$n"}},
    ],
}


@pytest.mark.parametrize("case", KNOWN)
def test_a_known_name_builds(database, case):
    assert KNOWN[case]().get_aggregation_pipeline() == KNOWN_STAGES[case]


def test_a_text_path_below_a_model_is_not_checked(database):
    # string paths are not checked; the first part still is
    assert frame().group_by("customer.countri").agg(
        n=agg.Count()
    ).get_aggregation_pipeline() == [
        {
            "$group": {
                "_id": {"countri": "$customer.countri"},
                "n": {"$sum": 1},
            }
        },
        {"$project": {"_id": 0, "countri": "$_id.countri", "n": "$n"}},
    ]
    assert frame().filter(
        {"customer.countri": 1}
    ).get_aggregation_pipeline() == [{"$match": {"customer.countri": 1}}]
    assert (frame().sort("customer.country")).get_aggregation_pipeline() == [
        {"$sort": {"customer.country": 1}}
    ]
    assert (frame().sort("customer.countri")).get_aggregation_pipeline() == [
        {"$sort": {"customer.countri": 1}}
    ]


def test_a_subscript_on_a_declared_field_is_refused(database):
    with pytest.raises(QueryError, match=r"subscript|attribute"):
        FrameOrder.customer["country"]
