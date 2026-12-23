"""The criteria of `find`: comparisons on model fields, several criteria in
one call, a plain dictionary, values written the way they are stored (docs/odm/
find.md, "Criteria")."""

import datetime
from enum import StrEnum

import pytest
from pydantic import BaseModel

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Category(BaseModel):
    name: str


class Product(Document):
    name: str
    price: float
    stock: int = 0
    made: datetime.datetime | None = None
    category: Category


class Color(StrEnum):
    RED = "red"
    BLUE = "blue"


class Paint(Document):
    name: str
    color: Color


async def add_products() -> None:
    now = datetime.datetime.now(tz=datetime.UTC)
    day = datetime.timedelta(days=1)
    await Product.insert_many(
        [
            Product(
                name="Tony's",
                price=3.0,
                stock=10,
                made=now - 3 * day,
                category=Category(name="Chocolate"),
            ),
            Product(
                name="Twix",
                price=4.0,
                stock=2,
                made=now - 10 * day,
                category=Category(name="Candy"),
            ),
            Product(
                name="Mars",
                price=8.0,
                stock=1,
                category=Category(name="Chocolate"),
            ),
            Product(
                name="Gum",
                price=12.0,
                stock=4,
                made=now - 4 * day,
                category=Category(name="Candy"),
            ),
        ]
    )


@pytest.fixture
async def database():
    async with init(Product, Paint) as database:
        yield database


def test_one_criterion_stays_plain(database):
    query = Product.find_many(Product.price == 1)

    assert query.get_filter_query() == {"price": 1}


def test_several_criteria_are_joined_by_and(database):
    query = Product.find_many(Product.price == 1, Product.category.name >= "b")

    assert query.get_filter_query() == {
        "$and": [{"price": 1}, {"category.name": {"$gte": "b"}}]
    }


def test_a_later_find_adds_criteria_and_leaves_the_first_query_as_it_was(
    database,
):
    first = Product.find_many(Product.price == 1)
    second = first.find_many(Product.category.name >= "b")

    assert first.get_filter_query() == {"price": 1}
    assert second.get_filter_query() == {
        "$and": [{"price": 1}, {"category.name": {"$gte": "b"}}]
    }


def test_find_with_no_criteria_matches_every_document(database):
    assert Product.find().get_filter_query() == {}


async def test_a_datetime_bound_finds_the_documents_in_the_range(database):
    await add_products()
    now = datetime.datetime.now(tz=datetime.UTC)
    week_ago = now - datetime.timedelta(days=7)
    two_days_ago = now - datetime.timedelta(days=2)

    found = await Product.find(
        Product.made >= week_ago, Product.made <= two_days_ago
    ).to_list()

    assert sorted(row.name for row in found) == ["Gum", "Tony's"]


async def test_a_filter_dictionary_may_use_enum_members_as_keys_and_values(
    database,
):
    class FilterKey(StrEnum):
        COLOR = "color"
        RED = "red"

    await Paint.insert_many(
        [Paint(name="p1", color=Color.RED), Paint(name="p2", color=Color.BLUE)]
    )

    found = await Paint.find_many({FilterKey.COLOR: FilterKey.RED}).to_list()

    assert [row.name for row in found] == ["p1"]


async def test_every_kind_of_criterion_still_works(database):
    await add_products()

    assert len(await Product.find().to_list()) == 4
    assert len(await Product.find({}).to_list()) == 4
    assert len(await Product.find({"name": "Gum"}).to_list()) == 1
    assert len(await Product.find(Product.name == "Gum").to_list()) == 1
    both = Product.find(Product.name == "Gum", Product.name != "Mars")
    assert len(await both.to_list()) == 1
    assert (await Product.find_one(Product.name == "Twix")).name == "Twix"
