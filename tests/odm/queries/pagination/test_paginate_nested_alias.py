"""Cursor pagination resolves nested aliased fields when building `page.next`
and refuses a missing nested sort field on a projection instead of silently
emitting `None`."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class AddressPart(BaseModel):
    zip_code: str = Field(alias="zip")
    city: str


class Customer(Document):
    name: str
    address: AddressPart | None = None
    meta: dict[str, str] = Field(default_factory=dict)


class ShallowAddressPart(BaseModel):
    city: str


class ShallowCustomerProjection(BaseModel):
    id: PydanticObjectId = Field(alias="_id")
    name: str
    address: ShallowAddressPart


class RegionPart(BaseModel):
    postal_code: str = Field(alias="postal")


class LocationPart(BaseModel):
    region: RegionPart = Field(alias="reg")


class Warehouse(Document):
    label: str
    location: LocationPart = Field(alias="loc")


@pytest.fixture
async def database():
    async with init(Customer, Warehouse) as database:
        yield database


async def test_cursor_pagination_walks_nested_aliased_field_without_repeating(
    database,
):
    await Customer(name="c0a", address=None).insert()
    await Customer(name="c0b", address=None).insert()
    rows = [
        ("c3", "30003", "Chicago"),
        ("c1", "10001", "New York"),
        ("c5", "50005", "Des Moines"),
        ("c2", "20002", "Washington"),
        ("c4", "40004", "Louisville"),
    ]
    for name, zip_code, city in rows:
        await Customer(
            name=name, address=AddressPart(zip=zip_code, city=city)
        ).insert()

    seen: list[str] = []
    page = await Customer.find().sort("address.zip").paginate(limit=2)
    steps = 0
    while True:
        steps += 1
        assert steps <= 6, f"cursor pagination looped: seen={seen}"
        seen.extend(item.name for item in page.items)
        if page.next is None:
            break
        page = (
            await Customer.find()
            .sort("address.zip")
            .paginate(limit=2, cursor=page.next)
        )

    assert set(seen[:2]) == {"c0a", "c0b"}
    assert seen[2:] == ["c1", "c2", "c3", "c4", "c5"]
    assert steps == 4


async def test_cursor_pagination_walks_deeply_nested_aliased_fields(database):
    for label, postal in [
        ("w2", "B2"),
        ("w4", "D4"),
        ("w1", "A1"),
        ("w3", "C3"),
    ]:
        await Warehouse(
            label=label,
            location=LocationPart(reg=RegionPart(postal=postal)),
        ).insert()

    seen: list[str] = []
    page = await Warehouse.find().sort("loc.reg.postal").paginate(limit=2)
    steps = 0
    while True:
        steps += 1
        assert steps <= 4, f"cursor pagination looped: seen={seen}"
        seen.extend(item.label for item in page.items)
        if page.next is None:
            break
        page = (
            await Warehouse.find()
            .sort("loc.reg.postal")
            .paginate(limit=2, cursor=page.next)
        )

    assert seen == ["w1", "w2", "w3", "w4"]
    assert steps == 2


async def test_cursor_pagination_refuses_missing_nested_field_in_projection(
    database,
):
    for name, zip_code, city in [
        ("c1", "10001", "New York"),
        ("c2", "20002", "Washington"),
        ("c3", "30003", "Chicago"),
    ]:
        await Customer(
            name=name, address=AddressPart(zip=zip_code, city=city)
        ).insert()

    with pytest.raises(QueryError) as caught:
        await (
            Customer.find()
            .project(ShallowCustomerProjection)
            .sort("address.zip")
            .paginate(limit=2)
        )

    assert "address.zip" in str(caught.value)
    assert caught.value.beanie_hint


async def test_cursor_pagination_walks_nested_mapping_field(database):
    for name, code in [("m2", "B"), ("m1", "A"), ("m3", "C")]:
        await Customer(name=name, meta={"code": code}).insert()

    seen: list[str] = []
    page = await Customer.find().sort("meta.code").paginate(limit=2)
    while True:
        seen.extend(item.name for item in page.items)
        if page.next is None:
            break
        page = (
            await Customer.find()
            .sort("meta.code")
            .paginate(limit=2, cursor=page.next)
        )

    assert seen == ["m1", "m2", "m3"]
