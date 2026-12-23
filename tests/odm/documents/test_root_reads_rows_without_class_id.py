"""Every read path treats a row without _class_id in an is_root=True collection
as an instance of the root class (row 1079 A / F32)."""

import pytest
from bson import DBRef, ObjectId

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Shape(Document):
    label: str

    class Settings:
        is_root = True


class Circle(Shape):
    radius: int = 1


class Canvas(Document):
    title: str
    main_shape: Link[Shape]


class Asset(Document):
    label: str

    class Settings:
        is_root = True


class ArchivedAsset(Asset):
    note: str = ""

    class Settings:
        use_soft_delete = True


class ActiveSubAsset(Asset):
    department: str = ""


class ArchivedSubAsset(ActiveSubAsset):
    reason: str = ""

    class Settings:
        use_soft_delete = True


class Vehicle(Document):
    label: str

    class Settings:
        is_root = True
        class_key = "kind"


class Truck(Vehicle):
    tons: int = 1


async def test_root_find_and_with_children_read_row_without_class_id():
    async with init(Shape, Circle):
        legacy_id = ObjectId()
        await Shape.get_pymongo_collection().insert_one(
            {"_id": legacy_id, "label": "legacy"}
        )
        await Shape(label="root_row").insert()
        await Circle(label="circle_row", radius=5).insert()

        root_only = await Shape.find().to_list()
        assert sorted(item.label for item in root_only) == [
            "legacy",
            "root_row",
        ]
        assert all(type(item) is Shape for item in root_only)

        with_kids = await Shape.find(with_children=True).to_list()
        assert sorted(item.label for item in with_kids) == [
            "circle_row",
            "legacy",
            "root_row",
        ]
        by_label = {item.label: item for item in with_kids}
        assert type(by_label["legacy"]) is Shape
        assert type(by_label["root_row"]) is Shape
        assert type(by_label["circle_row"]) is Circle

        # Child class must never claim rows without _class_id
        circles = await Circle.find().to_list()
        assert [item.label for item in circles] == ["circle_row"]
        circles_kids = await Circle.find(with_children=True).to_list()
        assert [item.label for item in circles_kids] == ["circle_row"]


async def test_root_get_and_find_one_read_row_without_class_id():
    async with init(Shape, Circle):
        legacy_id = ObjectId()
        await Shape.get_pymongo_collection().insert_one(
            {"_id": legacy_id, "label": "legacy"}
        )

        got = await Shape.get(legacy_id)
        assert type(got) is Shape
        assert got.label == "legacy"

        got_with_children = await Shape.get(legacy_id, with_children=True)
        assert type(got_with_children) is Shape
        assert got_with_children.label == "legacy"

        found_one = await Shape.find_one(Shape.label == "legacy")
        assert type(found_one) is Shape
        assert found_one.id == legacy_id

        assert await Circle.get(legacy_id) is None


async def test_root_count_and_exists_include_row_without_class_id():
    async with init(Shape, Circle):
        legacy_id = ObjectId()
        await Shape.get_pymongo_collection().insert_one(
            {"_id": legacy_id, "label": "legacy"}
        )
        await Shape(label="root_row").insert()
        await Circle(label="circle_row", radius=3).insert()

        assert await Shape.count() == 2
        assert await Shape.count(with_children=True) == 3
        assert await Shape.find(Shape.label == "legacy").exists() is True
        assert await Circle.count() == 1


async def test_root_aggregate_and_distinct_include_row_without_class_id():
    async with init(Shape, Circle):
        legacy_id = ObjectId()
        await Shape.get_pymongo_collection().insert_one(
            {"_id": legacy_id, "label": "legacy"}
        )
        await Shape(label="root_row").insert()
        await Circle(label="circle_row", radius=2).insert()

        root_agg = await Shape.aggregate(
            [{"$project": {"label": 1, "_id": 0}}]
        ).to_list()
        assert sorted(row["label"] for row in root_agg) == [
            "legacy",
            "root_row",
        ]

        all_agg = await Shape.aggregate(
            [{"$project": {"label": 1, "_id": 0}}], with_children=True
        ).to_list()
        assert sorted(row["label"] for row in all_agg) == [
            "circle_row",
            "legacy",
            "root_row",
        ]

        assert sorted(await Shape.distinct("label")) == ["legacy", "root_row"]

        child_agg = await Circle.aggregate(
            [{"$project": {"label": 1, "_id": 0}}]
        ).to_list()
        assert [row["label"] for row in child_agg] == ["circle_row"]


async def test_fetch_links_and_fetch_link_read_root_row_without_class_id():
    async with init(Shape, Circle, Canvas):
        legacy_id = ObjectId()
        await Shape.get_pymongo_collection().insert_one(
            {"_id": legacy_id, "label": "legacy"}
        )
        canvas = await Canvas(
            title="gallery",
            main_shape=Link(
                DBRef(Shape.beanie_model.collection_name, legacy_id), Shape
            ),
        ).insert()

        via_find = await Canvas.find(
            Canvas.id == canvas.id, fetch_links=True
        ).to_list()
        assert len(via_find) == 1
        assert type(via_find[0].main_shape) is Shape
        assert via_find[0].main_shape.label == "legacy"

        unfetched = await Canvas.get(canvas.id)
        assert unfetched is not None
        await unfetched.fetch_link(Canvas.main_shape)
        assert type(unfetched.main_shape) is Shape
        assert unfetched.main_shape.label == "legacy"


async def test_mixed_soft_delete_family_with_children_reads_row_without_class_id():
    async with init(Asset, ArchivedAsset, ActiveSubAsset, ArchivedSubAsset):
        legacy_id = ObjectId()
        await Asset.get_pymongo_collection().insert_one(
            {"_id": legacy_id, "label": "legacy_asset"}
        )
        await ArchivedAsset(label="active_child", note="ok").insert()
        deleted_child = await ArchivedAsset(
            label="deleted_child", note="gone"
        ).insert()
        await deleted_child.delete()
        await ActiveSubAsset(label="sub_active", department="eng").insert()
        deleted_sub = await ArchivedSubAsset(
            label="sub_deleted", department="eng", reason="old"
        ).insert()
        await deleted_sub.delete()

        visible = await Asset.find(with_children=True).to_list()
        assert sorted(item.label for item in visible) == [
            "active_child",
            "legacy_asset",
            "sub_active",
        ]
        by_label = {item.label: item for item in visible}
        assert type(by_label["legacy_asset"]) is Asset
        assert type(by_label["active_child"]) is ArchivedAsset

        # Non-root parent with mixed soft-delete children never claims root row
        sub_visible = await ActiveSubAsset.find(with_children=True).to_list()
        assert [item.label for item in sub_visible] == ["sub_active"]

        including_deleted = await Asset.find(
            with_children=True, with_deleted=True
        ).to_list()
        assert sorted(item.label for item in including_deleted) == [
            "active_child",
            "deleted_child",
            "legacy_asset",
            "sub_active",
            "sub_deleted",
        ]


async def test_custom_class_key_root_reads_row_without_class_key():
    async with init(Vehicle, Truck):
        legacy_id = ObjectId()
        await Vehicle.get_pymongo_collection().insert_one(
            {"_id": legacy_id, "label": "legacy_vehicle"}
        )
        await Truck(label="hauler", tons=10).insert()

        roots = await Vehicle.find().to_list()
        assert [item.label for item in roots] == ["legacy_vehicle"]
        assert type(roots[0]) is Vehicle

        got = await Vehicle.get(legacy_id)
        assert type(got) is Vehicle
        assert got.label == "legacy_vehicle"

        trucks = await Truck.find().to_list()
        assert [item.label for item in trucks] == ["hauler"]
