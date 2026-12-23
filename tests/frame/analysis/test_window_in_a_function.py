"""A window value inside a function call (`agg.Coalesce(x, agg.Avg(...).over())`)
is accepted: a Frame lifts it into a temporary column (docs/frame/recipes.md
"The share of each order in the total", docs/frame/errors.md "Windows")."""

import json

import pytest

from beanie import Document, agg
from beanie.fields import BeanieObjectId
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


class Reading(Document):
    """A value that may be missing, in a group."""

    region: str
    amount: float | None = None


@pytest.fixture
async def database():
    async with init(Product, Reading) as database:
        yield database


def window():
    return agg.Avg(Product.price).over(partition_by="name")


@pytest.mark.parametrize(
    "build",
    [
        lambda w: agg.Coalesce(Product.price, w),
        lambda w: agg.Coalesce(w, Product.price),
        lambda w: agg.Round(w, 2),
        lambda w: agg.Greatest(Product.price, w),
        lambda w: agg.Least(w, 5),
        lambda w: agg.Clip(w, 0, 10),
        lambda w: agg.Pow(w, 2),
        lambda w: agg.Mod(Product.price, w),
        lambda w: agg.Abs(w),
        lambda w: agg.Op("$toLong", w),
        lambda w: agg.Concat("a", w),
        lambda w: agg.IsNull(w),
        lambda w: agg.When(Product.price > 1, w, 0),
        lambda w: agg.When(Product.price > 1, 0, w),
        lambda w: agg.Cast(w, "int"),
    ],
)
def test_a_window_value_inside_a_function_builds_a_pipeline(database, build):
    frame = Frame(Product).with_columns(x=build(window()))
    pipeline = json.loads(json.dumps(frame.get_aggregation_pipeline()))
    assert list(pipeline[0]) == ["$setWindowFields"]
    assert list(pipeline[-1]) == ["$unset"]


def test_a_plain_function_still_compiles(database):
    assert agg.Coalesce(Product.price, 0).expr == {"$ifNull": ["$price", 0]}


async def test_a_missing_value_is_filled_with_the_mean_of_its_group(database):
    """`Coalesce(amount, Avg(amount).over(partition_by="region"))` used to fail
    in the driver (`cannot encode object: WindowExpr`). It runs and gives the
    mean of the group, and the temporary column is not in the result."""
    await Reading.insert_many(
        [
            Reading(region="n", amount=10.0),
            Reading(region="n", amount=20.0),
            Reading(region="n"),
            Reading(region="s", amount=7.0),
            Reading(region="s"),
        ]
    )
    rows = await (
        Reading.find()
        .frame()
        .with_columns(
            filled=agg.Coalesce(
                Reading.amount,
                agg.Avg(Reading.amount).over(partition_by=Reading.region),
            )
        )
        .to_list()
    )
    assert sorted((r["region"], r["filled"]) for r in rows) == [
        ("n", 10.0),
        ("n", 15.0),
        ("n", 20.0),
        ("s", 7.0),
        ("s", 7.0),
    ]
    assert all(set(r) == {"_id", "region", "amount", "filled"} for r in rows)
