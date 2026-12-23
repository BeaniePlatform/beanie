"""docs/frame/when.md: the example of each way to read data, and every row of
the table "null and a missing field" that the tests of `tests/frame/when` do
not run (the same three documents as the page)."""

import pytest

from beanie import Document, agg
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Product(Document):
    name: str
    category: str = "none"
    price: float = 0.0
    qty: int = 0
    coupon: str | None = None


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


@pytest.fixture
async def coupons(database):
    await Product.get_pymongo_collection().insert_many(
        [
            {"name": "a", "coupon": None, "price": 3.0},
            {"name": "b", "price": 4.0},
            {"name": "c", "coupon": "X", "price": 5.0},
        ]
    )


@pytest.fixture
async def stock(database):
    for name, category, price, qty in [
        ("Tony's", "choc", 5.0, 10),
        ("Milka", "choc", 3.0, 0),
        ("Cola", "drink", 2.0, 50),
    ]:
        await Product(
            name=name, category=category, price=price, qty=qty
        ).insert()


@pytest.mark.usefixtures("stock")
async def test_whole_documents_a_total_for_each_category_and_a_table():
    """docs/frame/when.md "When to use Frame"."""
    products = await Product.find(Product.qty > 0).to_list()
    assert sorted(product.name for product in products) == ["Cola", "Tony's"]
    rows = await (
        Product.find()
        .frame()
        .group_by(Product.category)
        .agg(total=agg.Sum(Product.price))
        .sort("category")
        .to_list()
    )
    assert rows == [
        {"category": "choc", "total": 8.0},
        {"category": "drink", "total": 2.0},
    ]
    pytest.importorskip("polars")
    table = await (
        Product.find()
        .frame()
        .group_by(Product.category)
        .agg(total=agg.Sum(Product.price))
        .sort("category")
        .to_polars()
    )
    assert table.to_dicts() == rows


@pytest.mark.usefixtures("coupons")
async def test_to_list_shows_the_null_and_the_missing_field_differently():
    """docs/frame/when.md "null and a missing field"."""
    rows = (
        await Product.find()
        .frame()
        .sort("name")
        .select("name", "coupon")
        .to_list()
    )
    assert [("coupon" in row, row.get("coupon")) for row in rows] == [
        (True, None),
        (False, None),
        (True, "X"),
    ]


@pytest.mark.usefixtures("coupons")
async def test_the_exports_show_both_as_null_and_every_row_has_the_column():
    """docs/frame/when.md "null and a missing field"."""
    pytest.importorskip("pandas")
    table = await (
        Product.find()
        .frame()
        .sort("name")
        .select("name", "coupon")
        .to_pandas()
    )
    assert list(table.columns) == ["id", "name", "coupon"]
    assert table["coupon"].isna().tolist() == [True, True, False]


@pytest.mark.usefixtures("coupons")
async def test_count_counts_both():
    """docs/frame/when.md "null and a missing field"."""
    assert await Product.find().frame().count().value() == 3


@pytest.mark.usefixtures("coupons")
async def test_drop_nulls_drops_both_and_fill_null_fills_both():
    """docs/frame/when.md "null and a missing field"."""
    kept = await Product.find().frame().drop_nulls("coupon").to_list()
    assert [row["name"] for row in kept] == ["c"]
    filled = await (
        Product.find()
        .frame()
        .fill_null(coupon="none")
        .sort("name")
        .select("name", "coupon")
        .to_list()
    )
    assert [row["coupon"] for row in filled] == ["none", "none", "X"]


@pytest.mark.usefixtures("coupons")
async def test_is_null_is_true_for_both():
    """docs/frame/when.md "null and a missing field"."""
    rows = await (
        Product.find()
        .frame()
        .with_columns(empty=agg.IsNull("coupon"))
        .sort("name")
        .select("name", "empty")
        .to_list()
    )
    assert [row["empty"] for row in rows] == [True, True, False]


@pytest.mark.usefixtures("coupons")
async def test_sum_avg_min_and_max_skip_both_and_count_counts_rows():
    """docs/frame/when.md "null and a missing field"."""
    await Product.get_pymongo_collection().insert_one({"name": "d"})
    rows = await (
        Product.find()
        .frame()
        .group_by("coupon")
        .agg(
            n=agg.Count(),
            total=agg.Sum("price"),
            low=agg.Min("coupon"),
            high=agg.Max("coupon"),
        )
        .sort("coupon")
        .to_list()
    )
    assert rows == [
        {"coupon": None, "n": 3, "total": 7.0, "low": None, "high": None},
        {"coupon": "X", "n": 1, "total": 5.0, "low": "X", "high": "X"},
    ]


@pytest.mark.usefixtures("coupons")
async def test_a_copy_of_a_column_keeps_what_it_read():
    """docs/frame/when.md "null and a missing field"."""
    rows = await (
        Product.find()
        .frame()
        .with_columns(copy=agg.Col("coupon"))
        .sort("name")
        .select("name", "copy")
        .to_list()
    )
    assert [("copy" in row, row.get("copy")) for row in rows] == [
        (True, None),
        (False, None),
        (True, "X"),
    ]
