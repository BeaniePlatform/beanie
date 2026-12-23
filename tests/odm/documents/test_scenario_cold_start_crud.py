"""Scenario tests for cold-start CRUD, queries/projections, soft delete, and
upsert with revision and soft-delete scope (odm-core.md ODM-01, ODM-04,
ODM-06, ODM-19)."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.fields import PydanticObjectId
from beanie.operators import AddToSet, Inc, Pull, Push
from beanie.queries import UpdateResponse, scope_stages
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Note(Document):
    title: str


class Product(Document):
    name: str
    category: str
    price: float
    in_stock: bool


class ShortProductProjection(BaseModel):
    name: str
    price: float


class SoftNote(Document):
    title: str

    class Settings:
        use_soft_delete = True


class Counter(Document):
    code: str
    hits: int = 0
    tags: list[str] = Field(default_factory=list)

    class Settings:
        use_revision = True
        use_soft_delete = True


async def test_cold_start_empty_db_minimal_document_crud():
    async with init(Note):
        database = Note.get_pymongo_database()
        assert await database.list_collection_names() == []
        assert await Note.find_all().to_list() == []
        assert await Note.count() == 0

        note = await Note(title="hello").insert()
        assert isinstance(note.id, PydanticObjectId)

        loaded = await Note.get(note.id)
        assert loaded is not None
        assert loaded.id == note.id
        assert loaded.title == "hello"

        loaded.title = "updated"
        await loaded.save()

        reloaded = await Note.get(note.id)
        assert reloaded is not None
        assert reloaded.title == "updated"

        await reloaded.delete()
        assert await Note.count() == 0
        assert await Note.get(note.id) is None


async def test_cold_start_query_sort_slice_projection_and_aggregation():
    async with init(Product):
        await Product.insert_many(
            [
                Product(
                    name="Pen", category="office", price=2.5, in_stock=True
                ),
                Product(
                    name="Notebook",
                    category="office",
                    price=8.0,
                    in_stock=True,
                ),
                Product(
                    name="Lamp", category="office", price=15.0, in_stock=False
                ),
                Product(
                    name="Chair", category="office", price=85.0, in_stock=True
                ),
                Product(
                    name="Mug", category="kitchen", price=12.0, in_stock=True
                ),
                Product(
                    name="Kettle",
                    category="kitchen",
                    price=35.0,
                    in_stock=True,
                ),
            ]
        )

        sliced = (
            await Product.find(Product.price < 20)
            .sort("-price")
            .skip(1)
            .limit(2)
            .to_list()
        )
        assert [(item.name, item.price) for item in sliced] == [
            ("Mug", 12.0),
            ("Notebook", 8.0),
        ]

        found_one = await Product.find_one(Product.name == "Kettle")
        assert found_one is not None
        assert found_one.category == "kitchen"
        assert found_one.price == 35.0

        assert await Product.find(Product.price < 20).count() == 4
        assert await Product.find(Product.name == "Mug").exists() is True
        assert await Product.find(Product.name == "Missing").exists() is False

        projected = (
            await Product.find(Product.category == "kitchen")
            .sort("price")
            .project(ShortProductProjection)
            .to_list()
        )
        assert projected == [
            ShortProductProjection(name="Mug", price=12.0),
            ShortProductProjection(name="Kettle", price=35.0),
        ]
        assert set(projected[0].model_dump().keys()) == {"name", "price"}

        grouped = await Product.aggregate(
            [
                *scope_stages(Product),
                {
                    "$group": {
                        "_id": "$category",
                        "total_price": {"$sum": "$price"},
                        "item_count": {"$sum": 1},
                    }
                },
                {"$sort": {"_id": 1}},
            ]
        ).to_list()
        assert grouped == [
            {"_id": "kitchen", "total_price": 47.0, "item_count": 2},
            {"_id": "office", "total_price": 110.5, "item_count": 4},
        ]


async def test_cold_start_soft_delete_restore_and_hard_delete():
    async with init(SoftNote):
        note = await SoftNote(title="draft").insert()
        assert note.id is not None

        await note.delete()

        assert await SoftNote.get(note.id) is None
        assert await SoftNote.find_all().to_list() == []
        assert await SoftNote.count() == 0

        marked = await SoftNote.get(note.id, with_deleted=True)
        assert marked is not None
        assert marked.beanie_state.deleted_at is not None
        assert await SoftNote.count(with_deleted=True) == 1

        raw_deleted = await SoftNote.find_one(
            SoftNote.id == note.id, with_deleted=True
        ).raw()
        assert raw_deleted is not None
        assert raw_deleted["_deleted_at"] is not None

        await marked.restore()
        restored = await SoftNote.get(note.id)
        assert restored is not None
        assert restored.title == "draft"
        assert restored.beanie_state.deleted_at is None
        assert await SoftNote.count() == 1

        await restored.delete(hard=True)
        assert await SoftNote.get(note.id, with_deleted=True) is None
        assert await SoftNote.count(with_deleted=True) == 0


async def test_upsert_with_revision_operators_and_soft_delete_scope():
    async with init(Counter):
        insert_result = await Counter.find_one(Counter.code == "alpha").upsert(
            Inc({Counter.hits: 1}),
            on_insert=Counter(code="alpha", hits=1),
        )
        assert insert_result is not None
        assert insert_result.upserted_count == 1
        inserted_id = insert_result.upserted_id
        assert inserted_id is not None

        inserted = await Counter.get(inserted_id)
        assert inserted is not None
        assert inserted.code == "alpha"
        assert inserted.hits == 1

        raw_after_insert = await Counter.find_one(
            Counter.id == inserted_id
        ).raw()
        assert raw_after_insert is not None
        first_revision = raw_after_insert["_revision_id"]
        assert first_revision is not None
        assert raw_after_insert.get("_deleted_at") is None

        updated = await Counter.find_one(Counter.code == "alpha").upsert(
            Inc({Counter.hits: 2}),
            Push({Counter.tags: "fresh"}),
            on_insert=Counter(code="alpha", hits=99),
            response_type=UpdateResponse.NEW_DOCUMENT,
        )
        assert isinstance(updated, Counter)
        assert updated.id == inserted_id
        assert updated.hits == 3
        assert updated.tags == ["fresh"]

        await Counter.find_one(Counter.code == "alpha").update(
            AddToSet({Counter.tags: "unique"})
        )
        await Counter.find_one(Counter.code == "alpha").update(
            AddToSet({Counter.tags: "unique"})
        )
        await Counter.find_one(Counter.code == "alpha").update(
            Pull({Counter.tags: "fresh"})
        )

        after_tag_ops = await Counter.get(inserted_id)
        assert after_tag_ops is not None
        assert after_tag_ops.tags == ["unique"]

        raw_after_update = await Counter.find_one(
            Counter.id == inserted_id
        ).raw()
        assert raw_after_update is not None
        assert raw_after_update["_revision_id"] != first_revision

        await after_tag_ops.delete()
        assert await Counter.get(inserted_id) is None

        replacement_result = await Counter.find_one(
            Counter.code == "alpha"
        ).upsert(
            Inc({Counter.hits: 1}),
            on_insert=Counter(code="alpha", hits=1),
        )
        assert replacement_result is not None
        assert replacement_result.upserted_count == 1
        assert replacement_result.upserted_id is not None
        assert replacement_result.upserted_id != inserted_id

        replacement = await Counter.get(replacement_result.upserted_id)
        assert replacement is not None
        assert replacement.hits == 1

        still_deleted = await Counter.get(inserted_id, with_deleted=True)
        assert still_deleted is not None
        assert still_deleted.beanie_state.deleted_at is not None
        assert still_deleted.hits == 3
        assert await Counter.count() == 1
        assert await Counter.count(with_deleted=True) == 2
