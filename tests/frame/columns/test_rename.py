"""`rename` sets the new name and unsets the old one, can swap two names, and
refuses input that would build a wrong stage (docs/frame/columns.md "rename")."""

import json

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


@pytest.fixture
async def stock(database):
    await Product(name="Ham", category="meat", price=4.0).insert()
    await Product(name="Tony", category="choc", price=2.0).insert()
    await Product(name="Choc", category="choc", price=3.0).insert()
    await Product(name="Dup", category="choc", price=3.0).insert()


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


def products():
    return Product.find().frame()


def test_rename_sets_the_new_name_and_unsets_the_old_one(database):
    frame = products().rename(price="amount", name="title")
    assert stages(frame) == [
        {"$set": {"amount": "$price", "title": "$name"}},
        {"$unset": ["price", "name"]},
    ]


def test_rename_can_swap_two_names(database):
    frame = products().rename(name="category", category="name")
    assert stages(frame) == [
        {"$set": {"category": "$name", "name": "$category"}}
    ]


def test_rename_reaches_into_a_nested_name(database):
    frame = products().raw_stage({"$match": {}}).rename(**{"a.b": "c"})
    assert stages(frame)[1] == {"$set": {"c": "$a.b"}}


@pytest.mark.parametrize(
    "mapping,message,hint",
    [
        (
            {},
            "rename needs at least one name",
            "Give the old name as the keyword and the new name as the value, "
            "for example rename(price='amount').",
        ),
        (
            {"price": "cost", "name": "cost"},
            "two fields would be named 'cost'",
            "Give each field its own new name.",
        ),
        (
            {"price": ""},
            "the new name of 'price' must be a plain text, got ''",
            "Give the new name as text, for example rename(price='amount').",
        ),
        (
            {"price": "$cost"},
            "the new name of 'price' must be a plain text, got '$cost'",
            "Give the new name as text, for example rename(price='amount').",
        ),
        (
            {"price": 3},
            "the new name of 'price' must be a plain text, got 3",
            "Give the new name as text, for example rename(price='amount').",
        ),
    ],
    ids=["no name", "two to one", "empty", "a dollar", "a number"],
)
def test_rename_refuses_bad_input(database, mapping, message, hint):
    with pytest.raises(QueryError) as caught:
        products().rename(**mapping)
    assert str(caught.value) == message
    assert caught.value.beanie_hint == hint


def test_rename_to_the_same_name_does_nothing(database):
    assert stages(products().rename(price="price")) == []


async def test_rename_gives_the_rows_the_new_name(stock):
    rows = await (
        products().rename(price="amount").sort("name").limit(1).to_list()
    )
    assert rows[0]["amount"] == pytest.approx(3.0)
    assert "price" not in rows[0]


async def test_rename_swaps_two_names_on_the_rows(stock):
    rows = await (
        products()
        .rename(name="category", category="name")
        .sort("price")
        .to_list()
    )
    assert {r["name"] for r in rows} == {"meat", "choc"}
    assert {r["category"] for r in rows} == {"Ham", "Tony", "Choc", "Dup"}
