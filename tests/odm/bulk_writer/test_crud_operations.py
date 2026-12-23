import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class CatalogItem(Document):
    quantity: int
    label: str = ""


class TrackedItem(Document):
    quantity: int
    label: str = ""

    class Settings:
        use_state_management = True


class TagPart(BaseModel):
    label: str


class TaggedItem(Document):
    quantity: int
    tags: list[TagPart] = Field(default_factory=list)
    extra: str | None = None


class Vehicle(Document):
    name: str

    class Settings:
        is_root = True


class Car(Vehicle):
    doors: int


class Boat(Vehicle):
    length: int


async def test_bulk_insert_commits_on_context_exit() -> None:
    async with init(CatalogItem):
        async with BulkWriter() as writer:
            await CatalogItem.insert_one(
                CatalogItem(quantity=1, label="first"), bulk_writer=writer
            )
            await CatalogItem.insert_one(
                CatalogItem(quantity=2, label="second"), bulk_writer=writer
            )
            assert await CatalogItem.find_all().to_list() == []

        stored = await CatalogItem.find_all().to_list()
        assert len(stored) == 2
        assert {(doc.quantity, doc.label) for doc in stored} == {
            (1, "first"),
            (2, "second"),
        }


async def test_bulk_updates_with_save_changes_find_one_and_find() -> None:
    async with init(TrackedItem):
        for index in range(5):
            await TrackedItem(quantity=index, label=f"item-{index}").insert()

        doc = await TrackedItem.find_one(TrackedItem.quantity == 0)
        assert doc is not None
        doc.quantity = 100

        async with BulkWriter() as writer:
            await doc.save_changes(bulk_writer=writer)
            await TrackedItem.find_one(TrackedItem.quantity == 1).update(
                Set({TrackedItem.quantity: 1000}), bulk_writer=writer
            )
            await TrackedItem.find(TrackedItem.quantity < 100).update(
                Set({TrackedItem.quantity: 2000}), bulk_writer=writer
            )

        all_docs = await TrackedItem.find_all().to_list()
        assert len(all_docs) == 5
        assert (
            len(await TrackedItem.find(TrackedItem.quantity == 100).to_list())
            == 1
        )
        assert (
            len(await TrackedItem.find(TrackedItem.quantity == 1000).to_list())
            == 1
        )
        assert (
            len(await TrackedItem.find(TrackedItem.quantity == 2000).to_list())
            == 3
        )


async def test_bulk_deletes_with_document_find_one_and_find() -> None:
    async with init(CatalogItem):
        for index in range(5):
            await CatalogItem(quantity=index, label=f"item-{index}").insert()

        doc = await CatalogItem.find_one(CatalogItem.quantity == 0)
        assert doc is not None

        async with BulkWriter() as writer:
            await doc.delete(bulk_writer=writer)
            await CatalogItem.find_one(CatalogItem.quantity == 1).delete(
                bulk_writer=writer
            )
            await CatalogItem.find(CatalogItem.quantity < 4).delete(
                bulk_writer=writer
            )

        remaining = await CatalogItem.find_all().to_list()
        assert len(remaining) == 1
        assert remaining[0].quantity == 4


async def test_queued_find_one_delete_forwards_pymongo_kwargs() -> None:
    async with init(CatalogItem):
        for index in range(3):
            await CatalogItem(quantity=index, label=f"item-{index}").insert()

        async with BulkWriter() as writer:
            await CatalogItem.find_one(CatalogItem.quantity == 0).delete(
                bulk_writer=writer, hint="_id_"
            )

        remaining = await CatalogItem.find_all().to_list()
        assert len(remaining) == 2
        assert {doc.quantity for doc in remaining} == {1, 2}


async def test_bulk_replace_with_document_and_find_one() -> None:
    async with init(CatalogItem):
        for index in range(5):
            await CatalogItem(quantity=index, label=f"item-{index}").insert()

        doc = await CatalogItem.find_one(CatalogItem.quantity == 0)
        assert doc is not None
        doc.quantity = 100
        replacement = CatalogItem(quantity=100, label="replaced")

        async with BulkWriter() as writer:
            await doc.replace(bulk_writer=writer)
            await CatalogItem.find_one(CatalogItem.quantity == 1).replace_one(
                replacement, bulk_writer=writer
            )

        all_docs = await CatalogItem.find_all().to_list()
        assert len(all_docs) == 5
        assert (
            len(await CatalogItem.find(CatalogItem.quantity == 100).to_list())
            == 2
        )


async def test_native_update_one_upsert_on_writer_when_row_matches() -> None:
    async with init(TaggedItem):
        for index in range(5):
            await TaggedItem(
                quantity=index,
                tags=[TagPart(label="alpha"), TagPart(label="beta")],
            ).insert()

        async with BulkWriter() as writer:
            await TaggedItem.find_one(TaggedItem.quantity == 1).update_one(
                {
                    "$addToSet": {
                        "tags": {
                            "$each": [
                                TagPart(label="ONE"),
                                TagPart(label="TWO"),
                            ]
                        }
                    },
                    "$setOnInsert": {},
                },
                bulk_writer=writer,
                upsert=True,
            )
            await writer.commit()

        all_docs = await TaggedItem.find_all().to_list()
        assert len(all_docs) == 5
        matched = await TaggedItem.find_one(TaggedItem.quantity == 1)
        assert matched is not None
        assert len(matched.tags) == 4
        assert {tag.label for tag in matched.tags} == {
            "alpha",
            "beta",
            "ONE",
            "TWO",
        }


async def test_native_update_one_upsert_on_writer_when_no_row_matches() -> (
    None
):
    async with init(TaggedItem):
        for index in range(5):
            await TaggedItem(
                quantity=index,
                tags=[TagPart(label="alpha"), TagPart(label="beta")],
            ).insert()

        async with BulkWriter() as writer:
            await TaggedItem.find_one(TaggedItem.quantity == -1000).update_one(
                {
                    "$addToSet": {
                        "tags": {
                            "$each": [
                                TagPart(label="ONE"),
                                TagPart(label="TWO"),
                            ]
                        }
                    },
                    "$setOnInsert": {"extra": "VALUE"},
                },
                bulk_writer=writer,
                upsert=True,
            )
            await writer.commit()

        all_docs = await TaggedItem.find_all().to_list()
        assert len(all_docs) == 6
        upserted = await TaggedItem.find_one(TaggedItem.quantity == -1000)
        assert upserted is not None
        assert upserted.extra == "VALUE"
        assert {tag.label for tag in upserted.tags} == {"ONE", "TWO"}


async def test_multiple_subclasses_sharing_root_collection_in_one_writer() -> (
    None
):
    async with init(Vehicle, Car, Boat):
        async with BulkWriter() as writer:
            await Car.insert_one(
                Car(name="sedan", doors=4), bulk_writer=writer
            )
            await Boat.insert_one(
                Boat(name="skiff", length=18), bulk_writer=writer
            )

        found = await Vehicle.find(with_children=True).to_list()
        assert len(found) == 2
        assert {type(doc) for doc in found} == {Car, Boat}
