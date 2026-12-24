"""Scenario tests for negative/error paths and recovery:
soft-deleted document write/refresh refusals, OnError.STRICT redaction and
polymorphic OnError.COLLECT, misspelled nested field UnknownFieldError and
invalid operator QueryError, and unsaved Link DocumentNotSavedError
(odm-core.md ODM-54, ODM-56, ODM-57, ODM-59)."""

from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import (
    DocumentNotFoundError,
    DocumentNotSavedError,
    QueryError,
    StoredDataError,
    UnknownFieldError,
)
from beanie.fields import Link
from beanie.operators import Nor, Not
from beanie.queries import OnError
from tests.support.database import init

pytestmark = pytest.mark.scenario


class SoftItem(Document):
    title: str

    class Settings:
        use_soft_delete = True


class WarehouseItem(Document):
    sku: str
    quantity: int


class Vehicle(Document):
    brand: str

    class Settings:
        is_root = True


class Car(Vehicle):
    doors: int


class CategoryPart(BaseModel):
    name: str


class CatalogProduct(Document):
    title: str
    category: CategoryPart


class Customer(Document):
    name: str


class CustomerOrder(Document):
    code: str
    customer: Link[Customer]


async def test_soft_deleted_document_refuses_save_replace_and_refresh() -> (
    None
):
    expected_hint = (
        "Call restore() on the SoftItem to bring it back, or pass "
        "with_deleted=True to write the marked row."
    )
    async with init(SoftItem):
        item = await SoftItem(title="orig").insert()
        await item.delete()

        item.title = "changed"
        with pytest.raises(DocumentNotFoundError) as save_err:
            await item.save()
        assert save_err.value.beanie_hint == expected_hint

        with pytest.raises(DocumentNotFoundError) as replace_err:
            await item.replace()
        assert replace_err.value.beanie_hint == expected_hint

        with pytest.raises(DocumentNotFoundError) as refresh_err:
            await item.refresh()
        assert refresh_err.value.beanie_hint == expected_hint

        raw = await SoftItem.find_one(
            SoftItem.id == item.id, with_deleted=True
        ).raw()
        assert raw is not None
        assert raw["title"] == "orig"
        assert raw["_deleted_at"] is not None


async def test_on_error_strict_redaction_and_polymorphic_collect() -> None:
    async with init(WarehouseItem, Vehicle, Car) as env:
        bad_insert = await WarehouseItem.get_pymongo_collection().insert_one(
            {"sku": "BROKEN", "quantity": "not-an-int"}
        )
        with pytest.raises(StoredDataError) as strict_err:
            await WarehouseItem.find_all().to_list()

        err = strict_err.value
        assert err.database == env.database.name
        assert err.collection == WarehouseItem.beanie_model.collection_name
        assert err.document_id == bad_insert.inserted_id
        assert err.field == "quantity"
        assert "not-an-int" not in str(err)

        valid_car = await Car(brand="Volvo", doors=4).insert()
        bad_car = await Vehicle.get_pymongo_collection().insert_one(
            {
                "brand": "BrokenCar",
                "doors": "bad",
                "_class_id": "Vehicle.Car",
            }
        )

        collected = await Vehicle.find(
            with_children=True, on_error=OnError.COLLECT
        ).to_list()
        assert len(collected.documents) == 1
        assert isinstance(collected.documents[0], Car)
        assert collected.documents[0].id == valid_car.id
        assert len(collected.errors) == 1
        assert collected.errors[0].id == bad_car.inserted_id


async def test_unknown_nested_field_and_invalid_operators_raise_with_hints() -> (
    None
):
    async with init(CatalogProduct):
        with pytest.raises(UnknownFieldError) as field_err:
            _ = CatalogProduct.category.nam == "books"
        assert "did you mean 'name'?" in str(field_err.value)
        assert "Check the spelling" in field_err.value.beanie_hint

        bad_not_operand: Any = True
        with pytest.raises(QueryError) as not_err:
            Not(bad_not_operand)
        assert "Not()" in str(not_err.value)
        assert "bool" in str(not_err.value)
        assert "Pass a model field comparison" in not_err.value.beanie_hint

        with pytest.raises(QueryError) as nor_err:
            await CatalogProduct.find(Nor()).to_list()
        assert "Nor()" in str(nor_err.value)
        assert "at least one query expression" in str(nor_err.value)
        assert "empty list or no arguments" in nor_err.value.beanie_hint


async def test_insert_with_unsaved_link_raises_document_not_saved_error() -> (
    None
):
    async with init(Customer, CustomerOrder):
        order = CustomerOrder(code="ORD-1", customer=Customer(name="Unsaved"))
        with pytest.raises(DocumentNotSavedError) as caught:
            await order.insert()
        assert "CustomerOrder.customer" in str(caught.value)
        assert "Insert the document first" in caught.value.beanie_hint
        assert await Customer.count() == 0
        assert await CustomerOrder.count() == 0
