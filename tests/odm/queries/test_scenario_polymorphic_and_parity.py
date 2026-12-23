"""Scenario tests for polymorphic custom class_key with_children CRUD,
cross-surface read scope parity across find/count/distinct/geoNear/
scope_stages/raw/Link with soft-delete, and typed vs raw Decimal/alias
query parity (odm-core.md ODM-48, ODM-70, ODM-71)."""

from decimal import Decimal
from typing import Any

import pytest
from bson import Decimal128
from pydantic import Field
from pymongo import GEOSPHERE, IndexModel

from beanie import Document
from beanie.fields import Link
from beanie.operators import Set
from beanie.queries import scope_stages
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Vehicle(Document):
    brand: str
    status: str = "active"

    class Settings:
        is_root = True
        class_key = "kind"


class Car(Vehicle):
    doors: int = 4


class ElectricCar(Car):
    battery_kwh: int = 75


class Place(Document):
    title: str
    location: dict[str, Any]

    class Settings:
        use_soft_delete = True
        indexes = [IndexModel([("location", GEOSPHERE)])]


class Venue(Document):
    title: str

    class Settings:
        is_root = True
        use_soft_delete = True


class SoftMuseum(Venue):
    wings: int = 1


class SoftTheater(Venue):
    seats: int = 100


class MuseumPass(Document):
    holder: str
    museum: Link[SoftMuseum]


class CatalogItem(Document):
    name: str
    unit_price: Decimal = Field(alias="up")


async def test_polymorphic_custom_class_key_with_children_crud() -> None:
    async with init(Vehicle, Car, ElectricCar):
        plain = await Vehicle(brand="Plain").insert()
        car = await Car(brand="Sedan", doors=4).insert()
        ev = await ElectricCar(brand="EV", doors=4, battery_kwh=100).insert()

        raw_ev = await Vehicle.find_one(
            Vehicle.id == ev.id, with_children=True
        ).raw()
        assert raw_ev is not None
        assert raw_ev["kind"] == "Vehicle.Car.ElectricCar"
        assert "_class_id" not in raw_ev

        # with_children=False (default) touches only plain Vehicle
        only_root = await Vehicle.find().to_list()
        assert [row.id for row in only_root] == [plain.id]
        assert await Vehicle.count() == 1

        await Vehicle.find().update(Set({Vehicle.status: "root-only"}))
        assert (await Vehicle.get(plain.id)).status == "root-only"
        assert (await Car.get(car.id)).status == "active"
        assert (await ElectricCar.get(ev.id)).status == "active"

        await Vehicle.find().delete()
        assert await Vehicle.count() == 0
        assert await Car.count() == 1
        assert await ElectricCar.count() == 1

        # Re-insert plain Vehicle and exercise with_children=True
        await Vehicle(brand="PlainAgain").insert()
        all_rows = await Vehicle.find(with_children=True).to_list()
        assert len(all_rows) == 3
        assert {type(row) for row in all_rows} == {Vehicle, Car, ElectricCar}
        assert await Vehicle.find(with_children=True).count() == 3

        await Vehicle.find(with_children=True).update(
            Set({Vehicle.status: "fleet-wide"})
        )
        updated_all = await Vehicle.find(with_children=True).to_list()
        assert all(row.status == "fleet-wide" for row in updated_all)

        await Vehicle.find(with_children=True).delete()
        assert await Vehicle.find(with_children=True).count() == 0


async def test_cross_surface_read_scope_parity_soft_delete_and_polymorphic() -> (
    None
):
    async with init(Place, Venue, SoftMuseum, SoftTheater, MuseumPass):
        await Place(
            title="LivePark",
            location={"type": "Point", "coordinates": [0.0, 0.0]},
        ).insert()
        deleted_place = await Place(
            title="OldPark",
            location={"type": "Point", "coordinates": [0.001, 0.001]},
        ).insert()
        await deleted_place.delete()

        live_museum = await SoftMuseum(title="ArtMuseum", wings=3).insert()
        deleted_museum = await SoftMuseum(
            title="ClosedMuseum", wings=2
        ).insert()
        await deleted_museum.delete()
        await SoftTheater(title="GrandTheater", seats=500).insert()

        live_pass = await MuseumPass(holder="Ada", museum=live_museum).insert()
        deleted_pass = await MuseumPass(
            holder="Bob", museum=deleted_museum
        ).insert()

        # Default scope (hides deleted rows and sibling SoftTheater)
        assert [p.title for p in await Place.find().to_list()] == ["LivePark"]
        assert await Place.count() == 1
        assert await Place.distinct("title") == ["LivePark"]
        geo_live = await Place.aggregate(
            [
                {
                    "$geoNear": {
                        "near": {"type": "Point", "coordinates": [0.0, 0.0]},
                        "distanceField": "dist",
                        "spherical": True,
                    }
                }
            ]
        ).to_list()
        assert [row["title"] for row in geo_live] == ["LivePark"]
        scoped_live = await Place.aggregate(
            [*scope_stages(Place), {"$sort": {"title": 1}}]
        ).to_list()
        assert [row["title"] for row in scoped_live] == ["LivePark"]
        raw_live = await Place.find().raw().to_list()
        assert [row["title"] for row in raw_live] == ["LivePark"]

        # Polymorphic SoftMuseum default scope (no deleted, no SoftTheater)
        assert [m.title for m in await SoftMuseum.find().to_list()] == [
            "ArtMuseum"
        ]
        assert await SoftMuseum.count() == 1
        assert await SoftMuseum.distinct("title") == ["ArtMuseum"]
        scoped_museums = await SoftMuseum.aggregate(
            [*scope_stages(SoftMuseum), {"$sort": {"title": 1}}]
        ).to_list()
        assert [row["title"] for row in scoped_museums] == ["ArtMuseum"]
        raw_museums = await SoftMuseum.find().raw().to_list()
        assert [row["title"] for row in raw_museums] == ["ArtMuseum"]

        # Link join hides soft-deleted target by default
        fetched_live = await MuseumPass.find_one(
            MuseumPass.id == live_pass.id, fetch_links=True
        )
        assert fetched_live is not None
        assert isinstance(fetched_live.museum, SoftMuseum)
        assert fetched_live.museum.id == live_museum.id

        fetched_deleted = await MuseumPass.find_one(
            MuseumPass.id == deleted_pass.id, fetch_links=True
        )
        assert fetched_deleted is not None
        assert not isinstance(fetched_deleted.museum, SoftMuseum)

        # with_deleted=True reveals deleted rows consistently across surfaces
        assert sorted(
            p.title for p in await Place.find(with_deleted=True).to_list()
        ) == ["LivePark", "OldPark"]
        assert await Place.find(with_deleted=True).count() == 2
        assert sorted(await Place.distinct("title", with_deleted=True)) == [
            "LivePark",
            "OldPark",
        ]
        geo_all = await Place.aggregate(
            [
                {
                    "$geoNear": {
                        "near": {"type": "Point", "coordinates": [0.0, 0.0]},
                        "distanceField": "dist",
                        "spherical": True,
                    }
                }
            ],
            with_deleted=True,
        ).to_list()
        assert sorted(row["title"] for row in geo_all) == [
            "LivePark",
            "OldPark",
        ]
        scoped_all = await Place.aggregate(
            [*scope_stages(Place, with_deleted=True), {"$sort": {"title": 1}}],
            with_deleted=True,
        ).to_list()
        assert [row["title"] for row in scoped_all] == ["LivePark", "OldPark"]
        raw_all = await Place.find(with_deleted=True).raw().to_list()
        assert sorted(row["title"] for row in raw_all) == [
            "LivePark",
            "OldPark",
        ]

        assert sorted(
            m.title for m in await SoftMuseum.find(with_deleted=True).to_list()
        ) == ["ArtMuseum", "ClosedMuseum"]
        assert await SoftMuseum.find(with_deleted=True).count() == 2
        assert sorted(
            await SoftMuseum.distinct("title", with_deleted=True)
        ) == ["ArtMuseum", "ClosedMuseum"]


async def test_typed_expression_raw_dict_and_raw_read_decimal_alias_parity() -> (
    None
):
    async with init(CatalogItem):
        cheap = await CatalogItem(name="pen", up=Decimal("2.25")).insert()
        exact = await CatalogItem(name="notebook", up=Decimal("4.50")).insert()
        pricey = await CatalogItem(name="lamp", up=Decimal("19.99")).insert()
        assert cheap.id is not None

        typed_rows = (
            await CatalogItem.find(CatalogItem.unit_price >= Decimal("4.50"))
            .sort("name")
            .to_list()
        )
        raw_dict_rows = (
            await CatalogItem.find({"up": {"$gte": Decimal128("4.50")}})
            .sort("name")
            .to_list()
        )
        raw_read_rows = (
            await CatalogItem.find(CatalogItem.unit_price >= Decimal("4.50"))
            .sort("name")
            .raw()
            .to_list()
        )

        expected_ids = [pricey.id, exact.id]
        assert [row.id for row in typed_rows] == expected_ids
        assert [row.id for row in raw_dict_rows] == expected_ids
        assert [row["_id"] for row in raw_read_rows] == expected_ids
        assert (
            await CatalogItem.find(
                CatalogItem.unit_price >= Decimal("4.50")
            ).count()
            == await CatalogItem.find(
                {"up": {"$gte": Decimal128("4.50")}}
            ).count()
            == 2
        )
