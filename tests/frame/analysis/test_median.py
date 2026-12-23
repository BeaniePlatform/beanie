"""`agg.Median` is exact by default, as in pandas and Polars (47, 48, 49, 50 gives
48.5), and `agg.Median(approximate=True)` is the `$median` of MongoDB (t-digest,
one of the values) for very large groups. The exact median holds the values of
a group in memory, so it has no window form (docs/frame/pandas-polars.md)."""

import random
import statistics

import pandas
import pytest
from pydantic import ConfigDict

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


class Mixed(Document):
    """A model that takes any field, so the test can store numbers, text and null."""

    model_config = ConfigDict(extra="allow")

    group: str = ""


@pytest.fixture
async def database():
    async with init(Product, Mixed) as database:
        yield database


async def medians(**given):
    frame = (
        Product.find()
        .frame()
        .group_by(Product.category)
        .agg(m=agg.Median(Product.price, **given))
        .sort("category")
    )
    return {row["category"]: row["m"] for row in await frame.to_list()}


async def fill(category, prices):
    for number, price in enumerate(prices):
        await Product(
            name=f"{category}{number}", category=category, price=price
        ).insert()


async def test_an_even_count_gives_the_value_between_the_two_middle_ones(
    database,
):
    await fill("even", [47.0, 48.0, 49.0, 50.0])
    assert await medians() == {"even": 48.5}


async def test_an_odd_count_gives_the_middle_value_and_the_order_is_free(
    database,
):
    await fill("odd", [10.0, 1.0, 2.0])
    assert await medians() == {"odd": 2.0}


async def test_one_value_is_its_own_median(database):
    await fill("one", [7.5])
    assert await medians() == {"one": 7.5}


async def test_the_exact_median_equals_the_pandas_and_statistics_value(
    database,
):
    generator = random.Random(889)
    expected = {}
    for category in ("a", "b", "c"):
        values = [
            float(generator.randint(0, 50))
            for _ in range(generator.choice([4, 5, 10, 11]))
        ]
        expected[category] = statistics.median(values)
        assert pandas.Series(values).median() == expected[category]
        await fill(category, values)
    assert await medians() == expected


async def test_the_approximate_median_is_one_of_the_values(database):
    await fill("even", [47.0, 48.0, 49.0, 50.0])
    got = (await medians(approximate=True))["even"]
    assert got in {47.0, 48.0, 49.0, 50.0}


async def test_only_numbers_count_and_a_group_with_none_gives_null(database):
    await Mixed(group="a", value=1).insert()
    await Mixed(group="a", value=None).insert()
    await Mixed(group="a", value="text").insert()
    await Mixed(group="a", value=3).insert()
    await Mixed(group="b", value=None).insert()
    await Mixed(group="b").insert()
    rows = await (
        Mixed.find()
        .frame()
        .group_by("group")
        .agg(m=agg.Median("value"))
        .to_list()
    )
    assert {row["group"]: row["m"] for row in rows} == {"a": 2.0, "b": None}


def test_the_exact_median_collects_the_values_and_the_approximate_one_is_the_mongodb_operator(
    database,
):
    assert agg.Median("price").compile() == {"$push": "$price"}
    assert agg.Median("price", approximate=True).compile() == {
        "$median": {"input": "$price", "method": "approximate"}
    }


def test_the_exact_median_has_no_window_form_and_says_how_to_get_one():
    with pytest.raises(QueryError) as caught:
        agg.Median("price").over(sort="price", window=3)
    assert "approximate=True" in str(caught.value)
    assert caught.value.beanie_hint
    window = agg.Median("price", approximate=True).over(sort="price", window=3)
    assert window is not None


@pytest.mark.parametrize("bad", ["yes", 1, None])
def test_approximate_is_a_bool(bad):
    with pytest.raises(QueryError):
        agg.Median("price", approximate=bad)
