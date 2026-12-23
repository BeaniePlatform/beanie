"""docs/odm/defining-a-document.md, the fields part as a story: a product with
a UUID id, a unique field, a decimal, a reference to another document, a binary
logo and a nested address is saved, read back, dumped to JSON with its aliases
and read from that JSON into an equal document; a second product with the same
sku is refused."""

import uuid
from decimal import Decimal
from typing import Annotated

import pytest
from bson import Binary, Decimal128, ObjectId
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.fields import BsonBinary, Indexed, PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.scenario

VENDOR = "5eb7cf5a86d9755df3a6c593"


class Address(BaseModel):
    city: str
    zip_code: str = Field(alias="zip")


class Product(Document):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    sku: Annotated[str, Indexed(unique=True)]
    price: Decimal
    vendor_id: PydanticObjectId | None = None
    logo: BsonBinary | None = None
    ship_from: Address | None = None


async def test_a_product_is_saved_read_back_dumped_to_json_and_read_from_it():
    async with init(Product):
        product = await Product(
            id=uuid.UUID(int=1),
            sku="a-1",
            price=Decimal("9.99"),
            vendor_id=VENDOR.upper(),
            logo=b"\xff\xfe",
            ship_from=Address(city="Oslo", zip="0150"),
        ).insert()
        row = await Product.get_pymongo_collection().find_one({})
        read = await Product.get(product.id)

        with pytest.raises(DuplicateKeyError):
            await Product(sku="a-1", price=Decimal("1")).insert()

    assert row == {
        "_id": Binary.from_uuid(uuid.UUID(int=1)),
        "sku": "a-1",
        "price": Decimal128("9.99"),
        "vendor_id": ObjectId(VENDOR),
        "logo": b"\xff\xfe",
        "ship_from": {"city": "Oslo", "zip": "0150"},
    }
    assert read is not None
    assert read.price == Decimal("9.99")
    assert read.vendor_id == ObjectId(VENDOR)
    assert bytes(read.logo) == b"\xff\xfe"
    assert isinstance(read.logo, Binary)
    assert read.ship_from == Address(city="Oslo", zip="0150")

    text = read.model_dump_json(by_alias=True)
    assert text == (
        '{"_id":"00000000-0000-0000-0000-000000000001","sku":"a-1",'
        '"price":"9.99","vendor_id":"5eb7cf5a86d9755df3a6c593",'
        '"logo":"//4=","ship_from":{"city":"Oslo","zip":"0150"}}'
    )
    assert Product.model_validate_json(text) == read
