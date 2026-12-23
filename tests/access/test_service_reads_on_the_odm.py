"""The reads of `DataService` are Beanie queries of the model of the collection:
the rows of a class family, the rows a soft delete marked, the values of a
filter and the counts of a collection are what the model says they are."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

import pytest
from bson import Binary, DBRef, Decimal128, Int64, ObjectId
from bson.binary import UuidRepresentation
from pydantic import BaseModel

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.exceptions import PolicyError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from beanie.platform.access._service import DataService
from beanie.platform.admin._shell import ShellCache
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Animal(Document):
    name: str = ""

    class Settings:
        name = "odm_animals"
        is_root = True


class Dog(Animal):
    barks: int = 0


class Pet(Document):
    name: str = ""

    class Settings:
        name = "odm_pets"
        is_root = True
        use_soft_delete = True
        use_state_management = True


class PetDog(Pet):
    barks: int = 0


class Kennel(Document):
    label: str = ""

    class Settings:
        name = "odm_kennels"


class SlotKey(BaseModel):
    shelf: int
    place: int


class Slot(Document):
    id: SlotKey
    label: str = ""

    class Settings:
        name = "odm_slots"


class Ledger(Document):
    amount: Any = None
    big: Any = None
    key: Any = None
    label: Any = None
    link: Any = None
    at: Any = None

    class Settings:
        name = "odm_ledgers"


class Keepsake(Document):
    name: str = ""

    class Settings:
        name = "odm_keepsakes"
        use_soft_delete = True


class Memo(Document):
    text: str = ""

    class Settings:
        name = "odm_memos"
        use_cache = True


class Plain(Document):
    n: int = 0

    class Settings:
        name = "odm_plains"


def _service(db: Any, *models: type[Document], **options: Any) -> DataService:
    return DataService(
        db,
        Policy(mode=Mode.FULL),
        models={
            name: model
            for model in models
            if (name := model.beanie_model.collection_name)
        },
        **options,
    )


async def _family(db: Any) -> DataService:
    await init_on(db, Animal, Dog)
    await db["odm_animals"].insert_many(
        [
            {"name": "cat", "_class_id": "Animal"},
            {"name": "rex", "_class_id": "Animal.Dog", "barks": 3},
            {"name": "plain"},
            {"name": "alien", "_class_id": "Alien"},
        ]
    )
    return _service(db, Animal)


async def test_a_service_needs_its_models() -> None:
    async with scratch_database("odm_bare") as db:
        options: dict[str, Any] = {}

        with pytest.raises(TypeError, match="models"):
            DataService(db, Policy(mode=Mode.FULL), **options)


# ------------------------------------------------- a class family


async def test_find_reads_the_children_and_hides_a_row_of_an_unknown_class() -> (
    None
):
    async with scratch_database("odm_family_find") as db:
        service = await _family(db)

        page = await service.find("odm_animals", sort={"name": 1})

    assert [row["name"] for row in page.documents] == ["cat", "plain", "rex"]
    assert page.documents[2]["barks"] == 3
    assert page.documents[2]["_class_id"] == "Animal.Dog"


async def test_count_distinct_and_aggregate_agree_on_the_family() -> None:
    async with scratch_database("odm_family_all") as db:
        service = await _family(db)

        count = await service.count("odm_animals")
        names = await service.distinct("odm_animals", "name")
        grouped = await service.aggregate(
            "odm_animals",
            [{"$group": {"_id": "$name"}}, {"$sort": {"_id": 1}}],
        )

    assert count == 3
    assert sorted(names.documents) == ["cat", "plain", "rex"]
    assert [row["_id"] for row in grouped.documents] == [
        "cat",
        "plain",
        "rex",
    ]


# ------------------------------------------------- soft delete


async def test_a_soft_deleted_row_is_hidden_until_with_deleted() -> None:
    async with scratch_database("odm_soft") as db:
        await init_on(db, Keepsake)
        await db["odm_keepsakes"].insert_many(
            [
                {"name": "kept"},
                {"name": "gone", "_deleted_at": dt.datetime(2026, 1, 1)},
            ]
        )
        service = _service(db, Keepsake)

        live = await service.find("odm_keepsakes")
        every = await service.find("odm_keepsakes", with_deleted=True)
        counted = (
            await service.count("odm_keepsakes"),
            await service.count("odm_keepsakes", with_deleted=True),
        )
        estimates = (
            await service.estimated_count("odm_keepsakes"),
            await service.estimated_count("odm_keepsakes", with_deleted=True),
        )
        joined = await service.aggregate(
            "odm_keepsakes", [{"$group": {"_id": "$name"}}]
        )

    assert [row["name"] for row in live.documents] == ["kept"]
    assert len(every.documents) == 2
    assert counted == (1, 2)
    assert estimates == (1, 2)
    assert [row["_id"] for row in joined.documents] == ["kept"]


async def test_the_estimated_count_of_a_plain_collection_is_the_metadata_count() -> (
    None
):
    async with scratch_database("odm_plain") as db:
        await init_on(db, Plain)
        await db["odm_plains"].insert_many([{"n": 1}, {"n": 2}, {"n": 3}])

        assert await _service(db, Plain).estimated_count("odm_plains") == 3


async def test_the_index_usage_of_a_soft_delete_collection_is_read() -> None:
    async with scratch_database("odm_usage") as db:
        await init_on(db, Keepsake)
        await db["odm_keepsakes"].insert_one({"name": "kept"})

        usage = await _service(db, Keepsake).index_usage("odm_keepsakes")

    assert "_id_" in usage


# ------------------------------------------------- the filter values


async def test_the_values_of_a_filter_reach_the_server_as_they_are() -> None:
    moment = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
    ident = uuid.UUID("8f0c0f6e-5f0a-4b0a-9a3a-0a1b2c3d4e5f")
    ref = DBRef("elsewhere", ObjectId("507f1f77bcf86cd799439011"))
    async with scratch_database("odm_values") as db:
        await init_on(db, Ledger)
        await db["odm_ledgers"].insert_one(
            {
                "amount": Decimal128("10.50"),
                "big": Int64(9007199254740993),
                "key": Binary.from_uuid(ident, UuidRepresentation.STANDARD),
                "label": "Abc",
                "link": ref,
                "at": moment.replace(tzinfo=None),
            }
        )
        service = _service(db, Ledger)
        filters: list[dict[str, Any]] = [
            {"amount": {"$numberDecimal": "10.50"}},
            {"big": {"$numberLong": "9007199254740993"}},
            {"key": {"$uuid": str(ident)}},
            {
                "label": {
                    "$regularExpression": {"pattern": "^ab", "options": "i"}
                }
            },
            {"link": {"$ref": "elsewhere", "$id": {"$oid": str(ref.id)}}},
            {"at": {"$date": "2026-12-01T00:00:00Z"}},
        ]

        counts = [await service.count("odm_ledgers", f) for f in filters]
        miss = await service.count(
            "odm_ledgers", {"amount": {"$numberDecimal": "10.51"}}
        )

    assert counts == [1] * len(filters)
    assert miss == 0


# ------------------------------------------------- cache, writes, guards


async def test_a_read_does_not_use_the_cache_of_the_model() -> None:
    async with scratch_database("odm_cache") as db:
        await init_on(db, Memo)
        memo = await Memo(text="first").insert()
        assert (await Memo.get(memo.id)) is not None
        await db["odm_memos"].update_one(
            {"_id": memo.id}, {"$set": {"text": "second"}}
        )
        service = _service(db, Memo)

        page = await service.find("odm_memos", {"_id": str(memo.id)})

    assert [row["text"] for row in page.documents] == ["second"]


@pytest.mark.parametrize("stage", ["$out", "$merge"])
async def test_a_pipeline_that_writes_is_refused_before_anything_runs(
    stage: str,
) -> None:
    async with scratch_database("odm_write_stage") as db:
        await init_on(db, Plain)
        await db["odm_plains"].insert_one({"n": 1})
        service = _service(db, Plain)

        with pytest.raises(PolicyError):
            await service.aggregate("odm_plains", [{stage: "odm_copy"}])

        assert "odm_copy" not in await db.list_collection_names()


async def test_the_shell_counts_through_the_service_and_its_rights() -> None:
    async with scratch_database("odm_shell") as db:
        await init_on(db, Plain, Keepsake)
        await db["odm_plains"].insert_many([{"n": 1}, {"n": 2}])
        await db["odm_keepsakes"].insert_one({"name": "kept"})
        role = AccessRole(
            name="keepsakes",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("odm_keepsakes"),),
            rights=frozenset({Right.READ}),
        )
        service = DataService(
            db,
            Policy(mode=Mode.READ_ONLY, person=effective([role])),
            models={"odm_plains": Plain, "odm_keepsakes": Keepsake},
        )

        shown = await ShellCache().counts(
            service, ["odm_plains", "odm_keepsakes"]
        )

    assert shown == {"odm_plains": "", "odm_keepsakes": "1"}


# ------------------------------------------------- joins into a class family


async def _kennels(db: Any) -> DataService:
    await init_on(db, Animal, Dog, Kennel)
    await db["odm_animals"].insert_many(
        [
            {"name": "cat", "_class_id": "Animal"},
            {"name": "rex", "_class_id": "Animal.Dog"},
            {"name": "alien", "_class_id": "Alien"},
        ]
    )
    await db["odm_kennels"].insert_one({"label": "north"})
    return _service(db, Kennel, Animal)


async def test_a_join_into_a_class_family_leaves_out_an_unknown_class() -> (
    None
):
    names = {"$project": {"_id": 0, "name": 1}}
    async with scratch_database("odm_join_family") as db:
        service = await _kennels(db)

        looked = await service.aggregate(
            "odm_kennels",
            [
                {
                    "$lookup": {
                        "from": "odm_animals",
                        "pipeline": [names],
                        "as": "found",
                    }
                }
            ],
        )
        united = await service.aggregate(
            "odm_kennels",
            [
                {"$project": {"_id": 0, "name": "$label"}},
                {"$unionWith": {"coll": "odm_animals", "pipeline": [names]}},
            ],
        )
        graphed = await service.aggregate(
            "odm_kennels",
            [
                {
                    "$graphLookup": {
                        "from": "odm_animals",
                        "startWith": "$label",
                        "connectFromField": "name",
                        "connectToField": "name",
                        "restrictSearchWithMatch": {"name": {"$exists": True}},
                        "as": "found",
                    }
                }
            ],
        )

    assert looked.documents[0]["found"] == [{"name": "cat"}, {"name": "rex"}]
    assert sorted(row["name"] for row in united.documents) == [
        "cat",
        "north",
        "rex",
    ]
    assert graphed.documents[0]["found"] == []


async def test_a_union_with_no_collection_has_nothing_to_scope() -> None:
    async with scratch_database("odm_union_documents") as db:
        service = await _kennels(db)

        page = await service.aggregate(
            "odm_kennels",
            [
                {"$project": {"_id": 0, "label": 1}},
                {
                    "$unionWith": {
                        "pipeline": [{"$documents": [{"label": "x"}]}]
                    }
                },
            ],
        )

    assert sorted(row["label"] for row in page.documents) == ["north", "x"]


async def test_a_graph_lookup_into_a_collection_without_a_scope_is_left_alone() -> (
    None
):
    async with scratch_database("odm_graph_plain") as db:
        await init_on(db, Kennel, Plain)
        await db["odm_kennels"].insert_one({"label": "north", "n": 1})
        await db["odm_plains"].insert_one({"n": 1})
        service = _service(db, Kennel, Plain)

        page = await service.aggregate(
            "odm_kennels",
            [
                {
                    "$graphLookup": {
                        "from": "odm_plains",
                        "startWith": "$n",
                        "connectFromField": "n",
                        "connectToField": "n",
                        "as": "found",
                    }
                }
            ],
        )

    assert [row["n"] for row in page.documents[0]["found"]] == [1]


async def test_a_model_with_a_composite_id_is_read_by_its_id() -> None:
    async with scratch_database("odm_composite") as db:
        await init_on(db, Slot)
        await db["odm_slots"].insert_one(
            {"_id": {"shelf": 1, "place": 2}, "label": "a"}
        )

        page = await _service(db, Slot).find(
            "odm_slots", {"_id": {"shelf": 1, "place": 2}}
        )

    assert [row["label"] for row in page.documents] == ["a"]


async def test_the_explained_size_leaves_out_the_rows_a_soft_delete_marked() -> (
    None
):
    async with scratch_database("odm_explain_soft") as db:
        await init_on(db, Keepsake)
        await db["odm_keepsakes"].insert_many(
            [
                {"name": "kept"},
                {"name": "gone", "_deleted_at": dt.datetime(2026, 1, 1)},
            ]
        )
        service = _service(db, Keepsake)

        live = await service.explain("odm_keepsakes", [])
        every = await service.explain("odm_keepsakes", [], with_deleted=True)

    assert (live.documents, every.documents) == (1, 2)


# ------------------------------------------------- every form of a join


def _looked(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "$lookup": {
            "from": "odm_animals",
            "localField": "label",
            "foreignField": "name",
            "as": "found",
            **(extra or {}),
        }
    }


async def _kennel_of_names(db: Any) -> DataService:
    await init_on(db, Animal, Dog, Kennel)
    await db["odm_animals"].insert_many(
        [
            {"name": "cat", "_class_id": "Animal"},
            {"name": "cat", "_class_id": "Alien"},
        ]
    )
    await db["odm_kennels"].insert_one({"label": "cat"})
    return _service(db, Kennel, Animal)


@pytest.mark.parametrize("with_deleted", [False, True])
async def test_a_join_leaves_out_an_unknown_class_whatever_with_deleted_says(
    with_deleted: bool,
) -> None:
    names = {"$project": {"_id": 0, "_class_id": 1}}
    async with scratch_database("odm_join_scope") as db:
        service = await _kennels(db)

        looked = await service.aggregate(
            "odm_kennels",
            [
                {
                    "$lookup": {
                        "from": "odm_animals",
                        "pipeline": [names],
                        "as": "found",
                    }
                }
            ],
            with_deleted=with_deleted,
        )
        united = await service.aggregate(
            "odm_kennels",
            [{"$unionWith": {"coll": "odm_animals", "pipeline": [names]}}],
            with_deleted=with_deleted,
        )

    assert looked.documents[0]["found"] == [
        {"_class_id": "Animal"},
        {"_class_id": "Animal.Dog"},
    ]
    assert {"_class_id": "Alien"} not in united.documents


@pytest.mark.parametrize("with_deleted", [False, True])
async def test_the_local_field_form_of_a_join_leaves_out_an_unknown_class(
    with_deleted: bool,
) -> None:
    async with scratch_database("odm_join_local") as db:
        service = await _kennel_of_names(db)

        page = await service.aggregate(
            "odm_kennels", [_looked()], with_deleted=with_deleted
        )

    assert [row["_class_id"] for row in page.documents[0]["found"]] == [
        "Animal"
    ]


async def test_the_local_field_form_is_scoped_in_a_facet_and_a_nested_join() -> (
    None
):
    async with scratch_database("odm_join_nested") as db:
        service = await _kennel_of_names(db)

        faceted = await service.aggregate(
            "odm_kennels", [{"$facet": {"inside": [_looked()]}}]
        )
        nested = await service.aggregate(
            "odm_kennels",
            [
                {
                    "$lookup": {
                        "from": "odm_kennels",
                        "pipeline": [_looked()],
                        "as": "again",
                    }
                }
            ],
        )

    inside = faceted.documents[0]["inside"][0]["found"]
    again = nested.documents[0]["again"][0]["found"]
    assert [row["_class_id"] for row in inside] == ["Animal"]
    assert [row["_class_id"] for row in again] == ["Animal"]


async def test_a_change_is_checked_against_the_live_rows_it_reaches_only() -> (
    None
):
    async with scratch_database("odm_change_reach") as db:
        await init_on(db, Pet, PetDog)
        await db["odm_pets"].insert_many(
            [
                {"name": "rex", "_class_id": "Pet.PetDog", "barks": 1},
                {
                    "name": "rex",
                    "_class_id": "Pet",
                    "_deleted_at": dt.datetime(2026, 1, 1),
                },
            ]
        )
        service = _service(db, Pet)

        result = await service.change(
            "odm_pets", {"name": "rex"}, {"barks": 2}
        )

        rows = await service.find("odm_pets", {"name": "rex"})

    assert result.affected == 1
    assert [row["barks"] for row in rows.documents] == [2]
