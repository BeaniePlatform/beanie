"""The cache scope is the database plus the collection: one class used in two
databases keeps the results apart and a write in one database does not clear
the other (docs odm/multiple-databases.md "Cache")."""

import pytest

from beanie import Document
from beanie.database import Database
from tests.support.database import init, scratch_database

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    price: int = 0

    class Settings:
        use_cache = True


async def names() -> list[str]:
    return sorted(p.name for p in await Product.find_all().to_list())


async def test_the_cache_keeps_the_databases_apart():
    async with (
        scratch_database("second") as second,
        init(Product, databases=[second]),
    ):
        await Product(name="first").insert()
        async with Database(second):
            await Product(name="second").insert()
        assert await names() == ["first"]
        async with Database(second):
            assert await names() == ["second"]
            await Product(name="more").insert()
            assert await names() == ["more", "second"]

        # the write in the second database did not clear the first
        await Product.get_pymongo_collection().insert_one(
            {"name": "raw", "price": 0}
        )
        assert await names() == ["first"]

        await Product.clear_cache()

        assert await names() == ["first", "raw"]
