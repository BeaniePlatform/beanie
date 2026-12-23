"""The name of the joined documents (docs/frame/join.md): the class name in
lower case by default, `as_` to choose, and a name that is already a column of
the rows is refused instead of replacing the column."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Supplier(Document):
    code: int
    name: str


class Product(Document):
    name: str
    supplier_id: int


class Shipment(Document):
    ref: str
    supplier: int


@pytest.fixture
async def database():
    async with init(Supplier, Product, Shipment) as database:
        await Supplier(code=1, name="Acme").insert()
        await Product(name="Steak", supplier_id=1).insert()
        await Shipment(ref="s1", supplier=1).insert()
        yield database


async def test_the_default_name_is_the_class_name_in_lower_case(database):
    rows = await (
        Product.find()
        .frame()
        .join(Supplier, left_on=Product.supplier_id, right_on=Supplier.code)
        .select("name", "supplier.name")
        .to_list()
    )
    assert [{k: v for k, v in row.items() if k != "_id"} for row in rows] == [
        {"name": "Steak", "supplier": {"name": "Acme"}}
    ]


async def test_a_default_name_that_is_a_column_is_refused_and_as_is_the_way_out(
    database,
):
    frame = Shipment.find().frame()
    with pytest.raises(QueryError) as caught:
        frame.join(Supplier, left_on=Shipment.supplier, right_on=Supplier.code)
    assert str(caught.value) == (
        "as_='supplier' would replace the column 'supplier'; give the "
        "joined documents another name with as_"
    )
    rows = await (
        frame.join(
            Supplier,
            left_on=Shipment.supplier,
            right_on=Supplier.code,
            as_="sup",
        )
        .select("ref", "sup.name")
        .to_list()
    )
    assert [{k: v for k, v in row.items() if k != "_id"} for row in rows] == [
        {"ref": "s1", "sup": {"name": "Acme"}}
    ]
