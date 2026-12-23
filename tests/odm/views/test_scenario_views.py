"""Scenario tests for View read operations through the public API only,
covering all documented read methods: find, find_one, find_all, count,
aggregate, distinct, sum, avg, min, and max."""

import pytest

from beanie import Document, View
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Product(Document):
    name: str
    category: str
    price: float


class CheapProductView(View):
    name: str
    category: str
    price_cents: int

    class Settings:
        source = Product
        name = "cheap_products"
        pipeline = [
            {"$match": {"price": {"$lt": 10}}},
            {
                "$project": {
                    "name": 1,
                    "category": 1,
                    "price_cents": {"$toInt": {"$multiply": ["$price", 100]}},
                }
            },
        ]


async def test_view_public_read_methods_end_to_end() -> None:
    async with init(Product, CheapProductView):
        await Product.insert_many(
            [
                Product(name="Milka", category="candy", price=5.5),
                Product(name="Bread", category="bakery", price=3.0),
                Product(name="Cookie", category="bakery", price=7.0),
                Product(name="Steak", category="meat", price=20.0),
            ]
        )

        all_cheap = await CheapProductView.find_all().sort("name").to_list()
        assert [item.name for item in all_cheap] == [
            "Bread",
            "Cookie",
            "Milka",
        ]
        assert [item.price_cents for item in all_cheap] == [300, 700, 550]

        mid_range = (
            await CheapProductView.find(CheapProductView.price_cents > 400)
            .sort("name")
            .to_list()
        )
        assert [item.name for item in mid_range] == ["Cookie", "Milka"]

        milka = await CheapProductView.find_one(
            CheapProductView.name == "Milka"
        )
        assert milka is not None
        assert milka.price_cents == 550
        assert milka.category == "candy"

        assert await CheapProductView.count() == 3

        grouped = await CheapProductView.aggregate(
            [{"$group": {"_id": None, "total": {"$sum": "$price_cents"}}}]
        ).to_list()
        assert grouped == [{"_id": None, "total": 1550}]

        categories = await CheapProductView.distinct("category")
        assert set(categories) == {"candy", "bakery"}

        assert await CheapProductView.sum(CheapProductView.price_cents) == 1550
        assert await CheapProductView.avg(
            CheapProductView.price_cents
        ) == pytest.approx(1550 / 3)
        assert await CheapProductView.min(CheapProductView.price_cents) == 300
        assert await CheapProductView.max(CheapProductView.price_cents) == 700

        await Product(name="Apple", category="fruit", price=2.0).insert()
        assert await CheapProductView.count() == 4
        assert await CheapProductView.min(CheapProductView.price_cents) == 200
