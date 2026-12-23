import pytest

from beanie import Document, View
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    title: str
    price: int


class ExpensiveProduct(View):
    title: str
    price: int

    class Settings:
        source = Product
        pipeline = [
            {"$match": {"price": {"$gt": 8}}},
            {"$project": {"title": 1, "price": 1}},
        ]


async def _seed_products() -> None:
    await Product.insert_many(
        [Product(title=f"item-{price}", price=price) for price in range(15)]
    )


async def test_view_returns_matching_projected_rows() -> None:
    async with init(Product, ExpensiveProduct):
        await _seed_products()

        rows = await ExpensiveProduct.find_all().to_list()

        assert len(rows) == 6
        assert all(isinstance(row, ExpensiveProduct) for row in rows)
        assert {row.price for row in rows} == set(range(9, 15))
        assert {row.title for row in rows} == {
            f"item-{price}" for price in range(9, 15)
        }


async def test_view_reflects_subsequent_source_writes_without_reinit() -> None:
    async with init(Product, ExpensiveProduct):
        await _seed_products()
        assert await ExpensiveProduct.count() == 6

        await Product(title="Gold", price=50).insert()

        assert await ExpensiveProduct.count() == 7
        gold = await ExpensiveProduct.find_one(
            ExpensiveProduct.title == "Gold"
        )
        assert gold is not None
        assert isinstance(gold, ExpensiveProduct)
        assert gold.title == "Gold"
        assert gold.price == 50


async def test_view_aggregate_runs_on_top_of_view_pipeline() -> None:
    async with init(Product, ExpensiveProduct):
        await _seed_products()

        results = await ExpensiveProduct.aggregate(
            [
                {"$set": {"flagged": 1}},
                {"$match": {"$expr": {"$lt": ["$price", 12]}}},
            ]
        ).to_list()

        assert len(results) == 3
        assert all(isinstance(row, dict) for row in results)
        assert {row["price"] for row in results} == {9, 10, 11}
        assert all(row["flagged"] == 1 for row in results)
