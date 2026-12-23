"""`_id` coercion in `DataService` by the id type the model declares: the first
call, sub-pipeline joins, integer/long/UUID ids, and text or ObjectId ids."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from bson import Binary, Int64, ObjectId
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import AccessError
from beanie.fields import PydanticObjectId
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

HEX = "507f1f77bcf86cd799439011"
BIG_INT = 5_000_000_001


class Item(Document):
    label: str = ""

    class Settings:
        name = "items"


class SlugItem(Document):
    id: str
    label: str = ""

    class Settings:
        name = "slug_items"


class NumberedItem(Document):
    id: int
    code: int = 0

    class Settings:
        name = "numbered_items"


class LongRecord(Document):
    id: int
    label: str = ""

    class Settings:
        name = "long_records"


class MixedIntRecord(Document):
    id: int
    label: str = ""

    class Settings:
        name = "mixed_int_records"


class UuidRecord(Document):
    id: uuid.UUID
    label: str = ""

    class Settings:
        name = "uuid_records"


class TextId(Document):
    id: str
    label: str = ""

    class Settings:
        name = "mixed_ids"


class ObjectIdOnly(Document):
    id: PydanticObjectId
    label: str = ""

    class Settings:
        name = "mixed_ids"


MODELS: dict[str, type[Document]] = {
    "items": Item,
    "slug_items": SlugItem,
    "numbered_items": NumberedItem,
    "long_records": LongRecord,
    "mixed_int_records": MixedIntRecord,
    "uuid_records": UuidRecord,
    "mixed_ids": TextId,
}


def _fresh(
    db: AsyncDatabase[Any], models: dict[str, type[Document]] | None = None
) -> DataService:
    """A DataService that knows the models of its collections and nothing
    else yet."""
    return DataService(db, Policy(mode=Mode.FULL), models=models or MODELS)


def _sub_match() -> list[dict[str, Any]]:
    return [{"$match": {"_id": HEX}}]


def _union_stage() -> dict[str, Any]:
    return {"$unionWith": {"coll": "items", "pipeline": _sub_match()}}


@pytest.fixture
async def catalog_db() -> Any:
    async with scratch_database("accid") as db:
        await init_on(db, Item, SlugItem, NumberedItem)
        await db["items"].insert_one({"_id": ObjectId(HEX), "label": "oid"})
        await db["slug_items"].insert_one({"_id": HEX, "label": "text"})
        await db["numbered_items"].insert_one({"_id": 1, "code": 1})
        yield db


@pytest.fixture
async def mixed_db() -> Any:
    async with scratch_database("accmix") as db:
        await db["mixed_ids"].insert_many(
            [
                {"_id": ObjectId(HEX), "label": "oid"},
                {"_id": "text-id", "label": "plain"},
            ]
        )
        yield db


# ---------------------------------------------- first-call schema discovery


async def test_find_on_first_call_coerces_object_id(
    catalog_db: AsyncDatabase[Any],
) -> None:
    page = await _fresh(catalog_db).find("items", {"_id": HEX})
    assert [doc["label"] for doc in page.documents] == ["oid"]


async def test_count_on_first_call_coerces_object_id(
    catalog_db: AsyncDatabase[Any],
) -> None:
    assert await _fresh(catalog_db).count("items", {"_id": HEX}) == 1


async def test_distinct_on_first_call_coerces_object_id(
    catalog_db: AsyncDatabase[Any],
) -> None:
    page = await _fresh(catalog_db).distinct("items", "label", {"_id": HEX})
    assert page.documents == ["oid"]


async def test_aggregate_on_first_call_coerces_object_id(
    catalog_db: AsyncDatabase[Any],
) -> None:
    page = await _fresh(catalog_db).aggregate("items", _sub_match())
    assert [doc["label"] for doc in page.documents] == ["oid"]


async def test_update_on_first_call_coerces_object_id(
    catalog_db: AsyncDatabase[Any],
) -> None:
    result = await _fresh(catalog_db).update(
        "items", {"_id": HEX}, {"$set": {"label": "changed"}}
    )
    assert result.matched == 1


async def test_delete_on_first_call_coerces_object_id(
    catalog_db: AsyncDatabase[Any],
) -> None:
    result = await _fresh(catalog_db).delete("items", {"_id": HEX})
    assert result.matched == 1


async def test_explain_on_first_call_coerces_object_id(
    catalog_db: AsyncDatabase[Any],
) -> None:
    explained = await _fresh(catalog_db).explain("items", _sub_match())
    assert "ObjectId" in repr(explained.plan)


async def test_text_id_collection_keeps_text_on_first_call(
    catalog_db: AsyncDatabase[Any],
) -> None:
    page = await _fresh(catalog_db).find("slug_items", {"_id": HEX})
    assert [doc["label"] for doc in page.documents] == ["text"]


async def test_first_and_second_find_calls_agree(
    catalog_db: AsyncDatabase[Any],
) -> None:
    service = _fresh(catalog_db)
    first = await service.find("items", {"_id": HEX})
    second = await service.find("items", {"_id": HEX})
    assert first.documents == second.documents


# ---------------------------------------------- joined sub-pipeline schemas


async def test_union_sub_pipeline_reads_joined_collection_schema(
    catalog_db: AsyncDatabase[Any],
) -> None:
    page = await _fresh(catalog_db).aggregate(
        "numbered_items", [_union_stage()]
    )
    values = [str(doc.get("label", doc.get("code"))) for doc in page.documents]
    assert sorted(values) == ["1", "oid"]


async def test_lookup_sub_pipeline_reads_joined_collection_schema(
    catalog_db: AsyncDatabase[Any],
) -> None:
    page = await _fresh(catalog_db).aggregate(
        "numbered_items",
        [
            {
                "$lookup": {
                    "from": "items",
                    "pipeline": _sub_match(),
                    "as": "found",
                }
            }
        ],
    )
    assert [doc["label"] for doc in page.documents[0]["found"]] == ["oid"]


async def test_explain_with_union_reads_joined_schema(
    catalog_db: AsyncDatabase[Any],
) -> None:
    explained = await _fresh(catalog_db).explain(
        "numbered_items", [_union_stage()]
    )
    assert "ObjectId" in repr(explained.plan)


async def test_join_inside_facet_reads_joined_schema(
    catalog_db: AsyncDatabase[Any],
) -> None:
    page = await _fresh(catalog_db).aggregate(
        "numbered_items", [{"$facet": {"all": [_union_stage()]}}]
    )
    labels = [
        str(doc.get("label", doc.get("code")))
        for doc in page.documents[0]["all"]
    ]
    assert sorted(labels) == ["1", "oid"]


# ------------------------------------------------ long, int+long, UUID ids


async def test_find_by_text_id_works_for_long_ids() -> None:
    async with scratch_database("acclong") as db:
        await init_on(db, LongRecord)
        await db["long_records"].insert_many(
            [
                {"_id": Int64(BIG_INT), "label": "big"},
                {"_id": Int64(BIG_INT + 1)},
            ]
        )
        page = await _fresh(db).find("long_records", {"_id": str(BIG_INT)})
        assert [doc["label"] for doc in page.documents] == ["big"]


async def test_find_by_text_id_works_for_mixed_int_and_long_ids() -> None:
    async with scratch_database("accint") as db:
        await init_on(db, MixedIntRecord)
        await db["mixed_int_records"].insert_many(
            [
                {"_id": 3, "label": "small"},
                {"_id": Int64(BIG_INT), "label": "big"},
            ]
        )
        page = await _fresh(db).find(
            "mixed_int_records", {"_id": {"$in": ["3", str(BIG_INT)]}}
        )
        assert sorted(doc["label"] for doc in page.documents) == [
            "big",
            "small",
        ]


async def test_find_by_text_id_works_for_uuid_ids() -> None:
    uid = uuid.UUID(int=77)
    async with scratch_database("accuuid") as db:
        await init_on(db, UuidRecord)
        await db["uuid_records"].insert_many(
            [{"_id": Binary.from_uuid(uid), "label": "matched"}]
        )
        page = await _fresh(db).find("uuid_records", {"_id": str(uid)})
        assert [doc["label"] for doc in page.documents] == ["matched"]


# ----------------------------------------------- text and ObjectId ids


async def test_a_text_id_model_keeps_hex_text_as_string(
    mixed_db: AsyncDatabase[Any],
) -> None:
    await mixed_db["mixed_ids"].insert_one({"_id": HEX, "label": "hex-text"})
    await init_on(mixed_db, TextId)
    service = _fresh(mixed_db, {"mixed_ids": TextId})

    single = await service.find("mixed_ids", {"_id": HEX})
    assert [doc["label"] for doc in single.documents] == ["hex-text"]

    many = await service.find("mixed_ids", {"_id": {"$in": [HEX, "text-id"]}})
    assert sorted(doc["label"] for doc in many.documents) == [
        "hex-text",
        "plain",
    ]


async def test_an_object_id_model_matches_hex_and_refuses_plain_text(
    mixed_db: AsyncDatabase[Any],
) -> None:
    await init_on(mixed_db, ObjectIdOnly)
    service = _fresh(mixed_db, {"mixed_ids": ObjectIdOnly})
    page = await service.find("mixed_ids", {"_id": HEX})
    assert [doc["label"] for doc in page.documents] == ["oid"]

    with pytest.raises(AccessError, match="not a valid ObjectId"):
        await service.find("mixed_ids", {"_id": "text-id"})


async def test_an_empty_collection_returns_empty_not_error() -> None:
    async with scratch_database("accempty") as db:
        await init_on(db, TextId)
        page = await _fresh(db).find("mixed_ids", {"_id": "abc"})
        assert page.documents == []
