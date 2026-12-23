"""`join`, `lookup` and `explode` (docs/frame/join.md "join", "Lift the joined
fields to the top", "lookup", "explode"): the stages they build, the shape of
the rows (a nested object for a join, a list for a lookup, one row per element
for an explode) and what happens to a row that has no match."""

import pytest
from pydantic import BaseModel

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import PydanticObjectId
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Supplier(Document):
    name: str


class Product(Document):
    name: str
    category: str
    price: float
    supplier_id: PydanticObjectId | None = None


class TagPart(BaseModel):
    label: str


class Basket(Document):
    tags: list[TagPart] = []
    note: str = ""


class OrderLinePart(BaseModel):
    sku: str
    qty: int


class Order(Document):
    items: list[OrderLinePart]


@pytest.fixture
async def database():
    async with init(Supplier, Product, Basket, Order) as database:
        yield database


async def test_explode_gives_one_row_per_element(database):
    doc = Basket(tags=[TagPart(label="a"), TagPart(label="b")])
    await doc.insert()

    frame = Basket.find().frame().explode(Basket.tags)
    assert frame.get_aggregation_pipeline() == [{"$unwind": "$tags"}]
    result = await frame.to_list()
    assert len(result) == 2
    assert {r["tags"]["label"] for r in result} == {"a", "b"}


async def test_a_left_join_keeps_the_row_without_a_match(database):
    supplier = await Supplier(name="Acme").insert()
    await Product(
        name="Widget",
        category="tools",
        price=9.99,
        supplier_id=supplier.id,
    ).insert()
    await Product(name="Orphan", category="tools", price=1.0).insert()

    frame = (
        Product.find()
        .frame()
        .join(Supplier, left_on=Product.supplier_id, how="left")
    )
    assert frame.get_aggregation_pipeline() == [
        {
            "$lookup": {
                "from": "Supplier",
                "localField": "supplier_id",
                "foreignField": "_id",
                "as": "supplier",
            }
        },
        {
            "$unwind": {
                "path": "$supplier",
                "preserveNullAndEmptyArrays": True,
            }
        },
    ]

    result = await frame.to_list()
    assert len(result) == 2
    widget = next(r for r in result if r["name"] == "Widget")
    assert widget["supplier"]["name"] == "Acme"
    orphan = next(r for r in result if r["name"] == "Orphan")
    assert orphan.get("supplier") is None


async def test_frame_join_fields_can_be_lifted_to_the_top(database):
    supplier = await Supplier(name="Acme").insert()
    await Product(
        name="Widget",
        category="tools",
        price=9.99,
        supplier_id=supplier.id,
    ).insert()

    lifted = await (
        Product.find()
        .frame()
        .join(Supplier, left_on=Product.supplier_id)
        .select("name", supplier_name=agg.Col("supplier.name"))
        .to_list()
    )
    assert [(r["name"], r["supplier_name"]) for r in lifted] == [
        ("Widget", "Acme")
    ]
    assert "supplier" not in lifted[0]

    kept = await (
        Product.find()
        .frame()
        .join(Supplier, left_on=Product.supplier_id)
        .with_columns(supplier_name=agg.Col("supplier.name"))
        .to_list()
    )
    assert kept[0]["supplier_name"] == "Acme"
    assert kept[0]["supplier"]["name"] == "Acme"


async def test_lookup_keeps_the_matches_as_a_list(database):
    supplier = await Supplier(name="Acme").insert()
    await Product(
        name="Widget",
        category="tools",
        price=9.99,
        supplier_id=supplier.id,
    ).insert()

    frame = (
        Product.find()
        .frame()
        .lookup(Supplier, left_on=Product.supplier_id, as_="suppliers")
    )
    assert frame.get_aggregation_pipeline() == [
        {
            "$lookup": {
                "from": "Supplier",
                "localField": "supplier_id",
                "foreignField": "_id",
                "as": "suppliers",
            }
        }
    ]
    result = await frame.to_list()
    assert isinstance(result[0]["suppliers"], list)
    assert result[0]["suppliers"][0]["name"] == "Acme"


def test_frame_join_is_inner_by_default(database):
    frame = Product.find().frame().join(Supplier, left_on=Product.supplier_id)
    assert (
        frame.get_aggregation_pipeline()[1]["$unwind"][
            "preserveNullAndEmptyArrays"
        ]
        is False
    )


def test_explode_can_keep_empty_rows_and_number_the_elements(database):
    frame = (
        Order.find().frame().explode(Order.items, keep_empty=True, index="pos")
    )
    assert frame.get_aggregation_pipeline() == [
        {
            "$unwind": {
                "path": "$items",
                "preserveNullAndEmptyArrays": True,
                "includeArrayIndex": "pos",
            }
        }
    ]


def test_an_empty_index_of_explode_is_refused(database):
    with pytest.raises(QueryError, match="index"):
        Frame(Basket).explode("tags", index="")


def test_join_may_not_cover_a_column_of_the_frame(database):
    with pytest.raises(QueryError, match="as_"):
        Frame(Product).join(Supplier, left_on="category", as_="name")


def test_lookup_may_not_cover_a_column_of_the_frame(database):
    with pytest.raises(QueryError, match="as_"):
        Frame(Product).lookup(Supplier, left_on="category", as_="name")
