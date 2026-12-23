"""`sum`, `avg`, `min` and `max` of one field, on the class and on a find
query (docs/odm/aggregate.md, "Sum, average, minimum, maximum")."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature

# (method name, result over the chocolate query, result over everything)
CASES = [
    ("sum", 8.0, 60.0),
    ("avg", 4.0, 15.0),
    ("max", 5.0, 40.0),
    ("min", 3.0, 3.0),
]


class Product(Document):
    name: str
    category: str
    price: float | None = None


class PricedProduct(Document):
    price: float = Field(alias="pr")
    name: str
    category: str


class Entry(Document):
    number: int = 0


class Item(Document):
    name: str = ""
    number: int = 0


@pytest.fixture
async def database():
    async with init(Product, PricedProduct, Entry, Item) as database:
        yield database


@pytest.fixture
async def products(database):
    rows = [
        ("a", "chocolate", 3.0),
        ("b", "chocolate", 5.0),
        ("c", "meat", 40.0),
        ("d", "tea", 12.0),
    ]
    for name, category, price in rows:
        await Product(name=name, category=category, price=price).insert()


@pytest.fixture
async def session(database):
    async with database.client.start_session() as session:
        yield session


# ---------------------------------------------------------- QA1: the four


@pytest.mark.parametrize("method_name, filtered, everything", CASES)
async def test_a_filtered_query_reads_only_its_matches(
    products, session, method_name, filtered, everything
):
    method = getattr(
        Product.find(Product.category == "chocolate"), method_name
    )

    assert await method(Product.price) == filtered
    assert await method(Product.price, session=session) == filtered


@pytest.mark.parametrize("method_name, filtered, everything", CASES)
async def test_a_query_with_no_matches_gives_none(
    products, session, method_name, filtered, everything
):
    method = getattr(Product.find(Product.category == "zzz"), method_name)

    assert await method(Product.price) is None
    assert await method(Product.price, session=session) is None


@pytest.mark.parametrize("method_name, filtered, everything", CASES)
async def test_the_class_reads_the_whole_collection(
    products, session, method_name, filtered, everything
):
    method = getattr(Product, method_name)

    assert await method(Product.price) == everything
    assert await method(Product.price, session=session) == everything


@pytest.mark.parametrize("method_name, filtered, everything", CASES)
async def test_the_class_on_an_empty_collection_gives_none(
    database, session, method_name, filtered, everything
):
    method = getattr(Product, method_name)

    assert await method(Product.price) is None
    assert await method(Product.price, session=session) is None


async def test_a_document_without_the_field_is_left_out(products):
    collection = Product.get_pymongo_collection()
    await collection.insert_one({"name": "nofield", "category": "chocolate"})
    await collection.insert_one(
        {"name": "nullfield", "category": "chocolate", "price": None}
    )

    assert await Product.sum(Product.price) == 60.0
    assert await Product.avg(Product.price) == 15.0
    assert (
        await Product.find(Product.category == "chocolate").avg(Product.price)
        == 4.0
    )


# ------------------------------------------------------ QA2: the name


@pytest.fixture
async def priced(database):
    for price in (1, 5, 9):
        await PricedProduct(pr=price, name="x", category="y").insert()


async def test_a_field_with_an_alias_is_read_through_its_alias(priced):
    assert await PricedProduct.sum(PricedProduct.price) == 15
    assert await PricedProduct.avg(PricedProduct.price) == 5
    assert await PricedProduct.max(PricedProduct.price) == 9
    assert await PricedProduct.min(PricedProduct.price) == 1


async def test_the_python_name_and_the_stored_name_give_the_same_value(priced):
    for form in (PricedProduct.price, "price", "pr"):
        assert await PricedProduct.sum(form) == 15
        assert await PricedProduct.min(form) == 1


async def test_max_and_min_of_the_id_use_the_stored_name(database):
    first = await Item(number=1).insert()
    second = await Item(number=2).insert()

    assert await Item.max(Item.id) == max(first.id, second.id)
    assert await Item.min(Item.id) == min(first.id, second.id)


async def test_a_plain_id_string_means_the_stored_id(database):
    first = await Item(number=1).insert()
    second = await Item(number=2).insert()

    assert await Item.max("id") == max(first.id, second.id)


async def test_aggregates_of_a_text_or_unknown_field_are_not_refused(database):
    await Item(name="b", number=2).insert()
    await Item(name="a", number=1).insert()

    assert await Item.sum(Item.name) == 0
    assert await Item.sum("nope") == 0
    assert await Item.avg(Item.name) is None
    assert await Item.avg("nope") is None
    assert await Item.min(Item.name) == "a"
    assert await Item.max(Item.name) == "b"
    assert await Item.min("nope") is None
    assert await Item.max("nope") is None


# ---------------------------------------------------- QA4: not a field


async def add_entries(count: int) -> None:
    await Entry.insert_many([Entry(number=n) for n in range(count)])


@pytest.mark.parametrize("name", ["sum", "avg", "max", "min"])
@pytest.mark.parametrize("value", [1, 2.5, True])
async def test_a_number_raises_with_a_hint(name, value, database):
    await add_entries(2)

    with pytest.raises(QueryError) as caught:
        await getattr(Entry.find(), name)(value)

    message = str(caught.value)
    assert name in message
    assert "count()" in message
    assert "literal" in message


@pytest.mark.parametrize("name", ["sum", "avg", "max", "min"])
async def test_a_number_raises_on_the_class_too(name, database):
    with pytest.raises(QueryError):
        await getattr(Entry, name)(1)


async def test_a_field_still_works(database):
    await add_entries(3)

    assert await Entry.sum(Entry.number) == 3
    assert await Entry.find().max("number") == 2
    assert await Entry.find().min(Entry.number) == 0
    assert await Entry.avg("number") == 1
