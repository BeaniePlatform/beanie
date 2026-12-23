"""Scenarios of the MCP tools on models with revisions, soft delete and a class hierarchy."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.actions import Restore, before_event
from beanie.fields import PydanticObjectId
from beanie.platform.access._collection_rules import CollectionRules
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.scenario

ALL = "*:view,query,add,change,delete"


async def _row(
    db: AsyncDatabase[Any], name: str, **filter: Any
) -> dict[str, Any]:
    """The stored document, read from the database as it is."""
    row = await db[name].find_one(filter)
    assert row is not None
    return row


def _insert(collection: str, *documents: dict[str, Any]) -> dict[str, Any]:
    return {
        "way": "object",
        "step": "insert",
        "collection": collection,
        "documents": list(documents),
    }


def _query(collection: str, *pipeline: dict[str, Any]) -> dict[str, Any]:
    return {"collection": collection, "pipeline": list(pipeline)}


def _object_change(
    collection: str, filter: dict[str, Any], **values: Any
) -> dict[str, Any]:
    return {
        "way": "object",
        "step": "change",
        "collection": collection,
        "filter": filter,
        "set": values,
    }


def _update(
    collection: str, filter: dict[str, Any], update: dict[str, Any]
) -> dict[str, Any]:
    return {
        "way": "query",
        "step": "update",
        "collection": collection,
        "filter": filter,
        "update": update,
    }


class Versioned(Document):
    n: int = 0

    class Settings:
        use_revision = True
        use_state_management = True


async def test_mcp_24_every_write_renews_the_revision_and_no_write_sets_it_by_hand() -> (
    None
):
    async with scratch_database("mcp_revision") as db:
        await init_on(db, Versioned, skip_indexes=True)
        box = LocalAssistant(db, ALL, models=[Versioned])
        added = await box.call("change", _insert("Versioned", {"n": 1}))
        assert added["ok"] is True, added
        (ident,) = added["ids"]
        stored = await db["Versioned"].find_one({})
        assert stored is not None
        revisions = [stored["_revision_id"]]
        assert revisions[0]
        updated = await box.call(
            "change", _update("Versioned", {"_id": ident}, {"$set": {"n": 2}})
        )
        assert updated["ok"] is True, updated
        revisions.append((await _row(db, "Versioned"))["_revision_id"])
        changed = await box.call(
            "change", _object_change("Versioned", {"_id": ident}, n=3)
        )
        assert changed["ok"] is True, changed
        row = await db["Versioned"].find_one({})
        assert row is not None
        revisions.append(row["_revision_id"])
        assert len(set(revisions)) == 3
        assert row["n"] == 3
        by_query = await box.call(
            "change",
            _update(
                "Versioned", {"_id": ident}, {"$set": {"_revision_id": "x"}}
            ),
        )
        assert_refused(by_query, "_revision_id")
        by_object = await box.call(
            "change",
            _object_change("Versioned", {"_id": ident}, _revision_id="x"),
        )
        assert_refused(by_object, "_revision_id")
        assert await db["Versioned"].find_one({}) == row


RESTORED: list[str] = []


class Customer(Document):
    name: str
    parent: PydanticObjectId | None = None

    class Settings:
        use_soft_delete = True


class Order(Document):
    customer: PydanticObjectId
    ref: str = ""

    class Settings:
        use_soft_delete = True

    @before_event(Restore)
    def on_restore(self) -> None:
        RESTORED.append(self.ref)


async def test_mcp_26_joins_hide_deleted_rows_and_restore_runs_hooks_by_object_only() -> (
    None
):
    RESTORED.clear()
    async with scratch_database("mcp_soft_join") as db:
        await init_on(db, Customer, Order, skip_indexes=True)
        live = await Customer(name="live").insert()
        gone = await Customer(name="gone").insert()
        await gone.delete()
        assert live.id is not None
        assert gone.id is not None
        await Order(customer=live.id, ref="a").insert()
        await Order(customer=gone.id, ref="b").insert()
        by_object = await Order(customer=live.id, ref="c").insert()
        by_query = await Order(customer=live.id, ref="d").insert()
        await by_object.delete()
        await by_query.delete()
        RESTORED.clear()
        box = LocalAssistant(
            db,
            ALL,
            models=[Customer, Order],
            collections={"Order": CollectionRules(run_hooks=True)},
        )
        lookup = {
            "$lookup": {
                "from": "Customer",
                "localField": "customer",
                "foreignField": "_id",
                "as": "who",
            }
        }
        union = {"$unionWith": {"coll": "Customer", "pipeline": []}}
        graph = {
            "$graphLookup": {
                "from": "Customer",
                "startWith": "$customer",
                "connectFromField": "parent",
                "connectToField": "_id",
                "as": "chain",
            }
        }
        for with_deleted in (False, True):
            request = {**_query("Order", lookup), "with_deleted": with_deleted}
            read = await box.call("query", request)
            assert read["ok"] is True, read
            who = {
                d["ref"]: [c["name"] for c in d["who"]]
                for d in read["documents"]
                if "ref" in d
            }
            assert who["a"] == ["live"]
            assert who["b"] == (["gone"] if with_deleted else [])
            united = await box.call(
                "query",
                {**_query("Order", union), "with_deleted": with_deleted},
            )
            assert united["ok"] is True, united
            names = {d["name"] for d in united["documents"] if "name" in d}
            assert names == ({"live", "gone"} if with_deleted else {"live"})
            chained = await box.call(
                "query",
                {**_query("Order", graph), "with_deleted": with_deleted},
            )
            assert chained["ok"] is True, chained
            chain = {
                d["ref"]: [c["name"] for c in d["chain"]]
                for d in chained["documents"]
            }
            assert chain["b"] == (["gone"] if with_deleted else [])
        restored = await box.call(
            "change",
            {
                "way": "object",
                "step": "restore",
                "collection": "Order",
                "filter": {"ref": "c"},
            },
        )
        assert restored["ok"] is True, restored
        assert RESTORED == ["c"]
        plain = await box.call(
            "change",
            {
                "way": "query",
                "step": "restore",
                "collection": "Order",
                "filter": {"ref": "d"},
            },
        )
        assert plain["ok"] is True, plain
        assert RESTORED == ["c"]
        marks = {
            row["ref"]: row["_deleted_at"]
            async for row in db["Order"].find({})
        }
        assert marks["c"] is None
        assert marks["d"] is None


class Parcel(Document):
    label: str

    class Settings:
        use_soft_delete = True


async def test_mcp_27_inserting_a_born_deleted_row_needs_the_delete_right() -> (
    None
):
    async with scratch_database("mcp_born_deleted") as db:
        await init_on(db, Parcel, skip_indexes=True)
        request = _insert(
            "Parcel",
            {
                "label": "born-deleted",
                "_deleted_at": {"$date": "2026-01-01T00:00:00Z"},
            },
        )
        adder = LocalAssistant(db, "Parcel:view,query,add", models=[Parcel])
        refused = await adder.call("change", request)
        assert_refused(refused, "delete")
        assert await db["Parcel"].count_documents({}) == 0
        both = LocalAssistant(
            db, "Parcel:view,query,add,delete", models=[Parcel]
        )
        done = await both.call("change", request)
        assert done["ok"] is True, done
        assert done["affected"] == 1
        row = await db["Parcel"].find_one({})
        assert row is not None
        assert row["label"] == "born-deleted"
        assert row["_deleted_at"] == datetime(2026, 1, 1, tzinfo=UTC).replace(
            tzinfo=None
        )


class Vehicle(Document):
    name: str = ""

    class Settings:
        is_root = True
        use_state_management = True
        use_soft_delete = True


class Car(Vehicle):
    doors: int = 4


class ElectricCar(Car):
    kwh: int = 0


class Bike(Vehicle):
    gears: int = 1


async def test_mcp_28_a_class_hierarchy_is_described_written_changed_and_soft_deleted() -> (
    None
):
    async with scratch_database("mcp_classes") as db:
        await init_on(db, Vehicle, Car, ElectricCar, Bike, skip_indexes=True)
        box = LocalAssistant(
            db,
            ALL,
            models=[Vehicle, Car, ElectricCar, Bike],
            collections={"Vehicle": CollectionRules(run_hooks=True)},
        )
        page = await box.call("describe", {"topic": "models"})
        rows = {row["model"]: row for row in page["models"]}
        assert rows["Vehicle"]["class_id"] == "Vehicle"
        assert "parent" not in rows["Vehicle"]
        assert rows["Vehicle"]["children"] == {
            "Vehicle.Bike": "Bike",
            "Vehicle.Car": "Car",
            "Vehicle.Car.ElectricCar": "ElectricCar",
        }
        assert rows["Car"]["parent"] == "Vehicle"
        assert rows["Car"]["children"] == {
            "Vehicle.Car.ElectricCar": "ElectricCar"
        }
        assert rows["ElectricCar"]["class_id"] == "Vehicle.Car.ElectricCar"
        assert rows["ElectricCar"]["parent"] == "Car"
        assert "children" not in rows["ElectricCar"]
        assert {r["class_key"] for r in rows.values()} == {"_class_id"}
        one = await box.call("describe", {"topic": "models", "model": "Car"})
        assert one["class_id"] == "Vehicle.Car"
        assert one["parent"] == "Vehicle"
        added = await box.call(
            "change",
            _insert(
                "Vehicle",
                {"name": "v"},
                {"_class_id": "Vehicle.Car", "name": "c", "doors": 2},
                {"_class_id": "Vehicle.Car.ElectricCar", "kwh": 5},
            ),
        )
        assert added["ok"] is True, added
        stored = {
            row["_class_id"]: row async for row in db["Vehicle"].find({})
        }
        assert set(stored) == {
            "Vehicle",
            "Vehicle.Car",
            "Vehicle.Car.ElectricCar",
        }
        assert stored["Vehicle.Car.ElectricCar"]["kwh"] == 5
        sibling = await box.call(
            "change",
            _insert("Vehicle", {"_class_id": "Vehicle.Car", "gears": 2}),
        )
        assert_refused(sibling, "gears")
        unknown = await box.call(
            "change", _insert("Vehicle", {"_class_id": "Nope"})
        )
        assert_refused(unknown, "Nope")
        assert await db["Vehicle"].count_documents({}) == 3
        electric = {"_class_id": "Vehicle.Car.ElectricCar"}
        valid = await box.call(
            "change", _object_change("Vehicle", electric, kwh=7)
        )
        assert valid["ok"] is True, valid
        reclass = await box.call(
            "change",
            _object_change("Vehicle", electric, _class_id="Vehicle.Car"),
        )
        assert_refused(reclass, "_class_id")
        mixed = await box.call(
            "change",
            {**_object_change("Vehicle", {}, kwh=9), "many": True},
        )
        assert_refused(mixed, "kwh")
        after = {row["_class_id"]: row async for row in db["Vehicle"].find({})}
        assert after["Vehicle.Car.ElectricCar"]["kwh"] == 7
        assert "kwh" not in after["Vehicle"]
        assert "kwh" not in after["Vehicle.Car"]
        gone = await box.call(
            "change",
            {
                "way": "object",
                "step": "delete",
                "collection": "Vehicle",
                "filter": electric,
            },
        )
        assert gone["ok"] is True, gone
        row = await db["Vehicle"].find_one(electric)
        assert row is not None
        assert row["_deleted_at"] is not None
        back = await box.call(
            "change",
            {
                "way": "object",
                "step": "restore",
                "collection": "Vehicle",
                "filter": electric,
            },
        )
        assert back["ok"] is True, back
        row = await db["Vehicle"].find_one(electric)
        assert row is not None
        assert row["_deleted_at"] is None
        assert row["_class_id"] == "Vehicle.Car.ElectricCar"
