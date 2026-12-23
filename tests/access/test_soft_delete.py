"""Soft delete, custom delete keys, delete rights, unmodeled delete, and id binding.

When models enable soft delete, `DataService` marks rows under each model's
stored delete key, excludes marked rows from reads/joins/updates unless
`with_deleted=True`, requires `DELETE` to touch the delete field, requires
`allow_hard_delete` and `HARD_DELETE` for hard deletes, requires `HARD_DELETE`
and binds single-row deletes to the counted `_id`.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.exceptions import PolicyError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._journal import Journal
from beanie.platform.access._policy import Policy
from beanie.platform.access._results import Page
from beanie.platform.access._role import effective
from beanie.platform.access._service import (
    DataService,
)
from tests.support.commands import CommandLog
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

GONE = dt.datetime(2026, 11, 20, 14, 2, tzinfo=dt.UTC)
KEEPSAKE_COLLECTION = "access_soft_keepsakes"


class Keepsake(Document):
    name: str

    class Settings:
        use_soft_delete = True
        name = KEEPSAKE_COLLECTION


class CustomKeyRecord(Document):
    name: str

    class Settings:
        name = "access_custom_key_records"
        use_soft_delete = True
        deleted_key = "gone"


class DefaultKeyRecord(Document):
    name: str
    custom_id: str = ""

    class Settings:
        name = "access_default_key_records"
        use_soft_delete = True


class PlainRecord(Document):
    name: str

    class Settings:
        name = "access_plain_records"


class V2CompatRecord(Document):
    name: str

    class Settings:
        name = "access_v2_compat_records"
        use_soft_delete = True


class SoftNote(Document):
    text: str = ""

    class Settings:
        name = "notes"
        use_soft_delete = True


class PlainNote(Document):
    text: str = ""

    class Settings:
        name = "plain_notes"


class Coupon(Document):
    k: str = ""

    class Settings:
        name = "coupons"
        use_soft_delete = True


class Modeled(Document):
    n: int = 0
    k: str = ""

    class Settings:
        name = "modeled"


def _names(page: Page) -> list[str]:
    return sorted(item["name"] for item in page.documents)


# ------------------------------------------------ soft delete with models


@pytest.fixture
async def keepsake_env() -> AsyncIterator[tuple[AsyncDatabase[Any], Keepsake]]:
    async with scratch_database("acc_soft_model") as db:
        await init_on(db, Keepsake)
        first = await Keepsake(name="first").insert()
        await Keepsake(name="second").insert()
        yield db, first


def _keepsake_service(db: AsyncDatabase[Any]) -> DataService:
    return DataService(
        db,
        Policy(mode=Mode.FULL, allow_hard_delete=True),
        audit=MemoryAudit(),
        models={KEEPSAKE_COLLECTION: Keepsake},
    )


def test_soft_collections_come_from_models(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    assert _keepsake_service(keepsake_env[0]).soft_delete == {
        KEEPSAKE_COLLECTION: "_deleted_at"
    }


async def test_document_delete_keeps_row_with_stamp(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    db, first = keepsake_env
    await first.delete()
    row = await db[KEEPSAKE_COLLECTION].find_one({"name": "first"})
    assert row is not None
    assert row["_deleted_at"] is not None


async def test_service_delete_only_marks_row(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    db, _ = keepsake_env
    service = _keepsake_service(db)
    result = await service.delete(KEEPSAKE_COLLECTION, {"name": "first"})
    assert result.affected == 1
    row = await db[KEEPSAKE_COLLECTION].find_one({"name": "first"})
    assert row is not None
    assert row["_deleted_at"] is not None
    assert any("hard" in note for note in result.notes)


async def test_service_reads_leave_deleted_rows_out(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    db, first = keepsake_env
    await first.delete()
    service = _keepsake_service(db)
    assert _names(await service.find(KEEPSAKE_COLLECTION, {})) == ["second"]
    assert await service.count(KEEPSAKE_COLLECTION, {}) == 1
    page = await service.distinct(KEEPSAKE_COLLECTION, "name")
    assert sorted(page.documents) == ["second"]


async def test_with_deleted_shows_every_row(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    db, first = keepsake_env
    await first.delete()
    service = _keepsake_service(db)
    page = await service.find(KEEPSAKE_COLLECTION, {}, with_deleted=True)
    assert _names(page) == ["first", "second"]
    assert await service.count(KEEPSAKE_COLLECTION, {}, with_deleted=True) == 2


async def test_aggregate_leaves_deleted_rows_out(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    db, first = keepsake_env
    await first.delete()
    service = _keepsake_service(db)
    pipeline = [{"$sort": {"name": 1}}]
    assert _names(await service.aggregate(KEEPSAKE_COLLECTION, pipeline)) == [
        "second"
    ]
    page = await service.aggregate(
        KEEPSAKE_COLLECTION, pipeline, with_deleted=True
    )
    assert _names(page) == ["first", "second"]


async def test_update_does_not_touch_deleted_rows(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    db, first = keepsake_env
    await first.delete()
    service = _keepsake_service(db)
    result = await service.update(
        KEEPSAKE_COLLECTION, {"name": "first"}, {"$set": {"name": "x"}}
    )
    assert result.matched == 0
    row = await db[KEEPSAKE_COLLECTION].find_one({"_id": first.id})
    assert row is not None
    assert row["name"] == "first"


async def test_hard_delete_removes_row_for_good(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    db, _ = keepsake_env
    service = _keepsake_service(db)
    result = await service.delete(
        KEEPSAKE_COLLECTION, {"name": "first"}, hard=True
    )
    assert result.affected == 1
    assert await db[KEEPSAKE_COLLECTION].find_one({"name": "first"}) is None


async def test_hard_delete_reaches_marked_row(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    db, first = keepsake_env
    await first.delete()
    service = _keepsake_service(db)
    await service.delete(KEEPSAKE_COLLECTION, {"name": "first"}, hard=True)
    assert await db[KEEPSAKE_COLLECTION].find_one({"name": "first"}) is None


async def test_dry_run_of_soft_delete_changes_nothing(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    db, _ = keepsake_env
    service = _keepsake_service(db)
    result = await service.delete(
        KEEPSAKE_COLLECTION, {"name": "first"}, dry_run=True
    )
    assert result.matched == 1
    row = await db[KEEPSAKE_COLLECTION].find_one({"name": "first"})
    assert row is not None
    assert row["_deleted_at"] is None


async def test_deleted_row_is_not_deleted_twice(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    db, first = keepsake_env
    await first.delete()
    before = await db[KEEPSAKE_COLLECTION].find_one({"name": "first"})
    assert before is not None
    stamp = before["_deleted_at"]
    service = _keepsake_service(db)
    result = await service.delete(KEEPSAKE_COLLECTION, {"name": "first"})
    assert result.matched == 0
    after = await db[KEEPSAKE_COLLECTION].find_one({"name": "first"})
    assert after is not None
    assert after["_deleted_at"] == stamp


async def test_estimated_count_leaves_marked_rows_out(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    db, first = keepsake_env
    await first.delete()
    service = _keepsake_service(db)
    assert await service.estimated_count(KEEPSAKE_COLLECTION) == 1
    assert (
        await service.estimated_count(KEEPSAKE_COLLECTION, with_deleted=True)
        == 2
    )


async def test_estimated_count_of_plain_collection_is_metadata_count() -> None:
    async with scratch_database("acc_plain_estimate") as db:
        await init_on(db, PlainRecord)
        await PlainRecord(name="first").insert()
        await PlainRecord(name="second").insert()
        service = DataService(
            db,
            Policy(mode=Mode.FULL),
            models={"access_plain_records": PlainRecord},
        )
        assert await service.estimated_count("access_plain_records") == 2


async def test_hard_delete_is_off_by_default(
    keepsake_env: tuple[AsyncDatabase[Any], Keepsake],
) -> None:
    db, _ = keepsake_env
    service = DataService(
        db,
        Policy(mode=Mode.FULL),
        audit=MemoryAudit(),
        models={KEEPSAKE_COLLECTION: Keepsake},
    )
    with pytest.raises(PolicyError, match="allow_hard_delete") as caught:
        await service.delete(KEEPSAKE_COLLECTION, {"name": "first"}, hard=True)
    assert caught.value.beanie_hint
    marked = await service.delete(KEEPSAKE_COLLECTION, {"name": "first"})
    assert marked.affected == 1


# -------------------------------------------- custom delete keys & v2 compat


@pytest.fixture
async def keys_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_soft_keys") as db:
        await init_on(db, CustomKeyRecord, DefaultKeyRecord, PlainRecord)
        await db["access_custom_key_records"].insert_many(
            [
                {"_id": 1, "name": "live", "gone": None},
                {"_id": 2, "name": "dead", "gone": GONE},
            ]
        )
        await db["access_default_key_records"].insert_many(
            [
                {"_id": 1, "name": "live", "_deleted_at": None},
                {"_id": 2, "name": "dead", "_deleted_at": GONE},
            ]
        )
        yield db


KEY_MODELS: dict[str, type[Document]] = {
    "access_custom_key_records": CustomKeyRecord,
    "access_default_key_records": DefaultKeyRecord,
    "access_plain_records": PlainRecord,
}


def _keys_service(
    db: AsyncDatabase[Any], mode: Mode = Mode.FULL
) -> DataService:
    return DataService(
        db,
        Policy(mode=mode, allow_hard_delete=True),
        models=KEY_MODELS,
    )


async def test_find_and_count_follow_custom_deleted_key(
    keys_db: AsyncDatabase[Any],
) -> None:
    service = _keys_service(keys_db)
    assert _names(await service.find("access_custom_key_records", {})) == [
        "live"
    ]
    assert await service.count("access_custom_key_records", {}) == 1
    page = await service.find(
        "access_custom_key_records", {}, with_deleted=True
    )
    assert _names(page) == ["dead", "live"]
    assert _names(await service.find("access_default_key_records", {})) == [
        "live"
    ]


async def test_delete_marks_row_under_custom_deleted_key(
    keys_db: AsyncDatabase[Any],
) -> None:
    service = _keys_service(keys_db)
    result = await service.delete(
        "access_custom_key_records", {"name": "live"}
    )
    assert result.affected == 1
    row = await keys_db["access_custom_key_records"].find_one({"_id": 1})
    assert row is not None
    assert row["gone"] is not None
    assert "_deleted_at" not in row
    assert _names(await service.find("access_custom_key_records", {})) == []


async def test_custom_key_marked_row_is_not_deleted_twice(
    keys_db: AsyncDatabase[Any],
) -> None:
    service = _keys_service(keys_db)
    result = await service.delete(
        "access_custom_key_records", {"name": "dead"}
    )
    assert result.affected == 0


async def test_aggregate_leaves_out_rows_marked_under_custom_key(
    keys_db: AsyncDatabase[Any],
) -> None:
    service = _keys_service(keys_db)
    page = await service.aggregate(
        "access_custom_key_records", [{"$project": {"name": 1}}]
    )
    assert _names(page) == ["live"]


async def test_joins_leave_out_rows_marked_under_custom_key(
    keys_db: AsyncDatabase[Any],
) -> None:
    service = _keys_service(keys_db)
    await keys_db["access_plain_records"].insert_one({"_id": 1, "name": "p"})
    sub = await service.aggregate(
        "access_plain_records",
        [
            {
                "$lookup": {
                    "from": "access_custom_key_records",
                    "pipeline": [{"$project": {"name": 1}}],
                    "as": "found",
                }
            }
        ],
    )
    assert [row["name"] for row in sub.documents[0]["found"]] == ["live"]
    await keys_db["access_plain_records"].update_one(
        {"_id": 1}, {"$set": {"ref": [1, 2]}}
    )
    local = await service.aggregate(
        "access_plain_records",
        [
            {
                "$lookup": {
                    "from": "access_custom_key_records",
                    "localField": "ref",
                    "foreignField": "_id",
                    "as": "found",
                }
            }
        ],
    )
    assert [row["name"] for row in local.documents[0]["found"]] == ["live"]


async def test_union_leaves_out_rows_marked_under_custom_key(
    keys_db: AsyncDatabase[Any],
) -> None:
    service = _keys_service(keys_db)
    await keys_db["access_plain_records"].insert_one({"_id": 1, "name": "p"})
    union = await service.aggregate(
        "access_plain_records",
        [{"$unionWith": "access_custom_key_records"}],
    )
    assert _names(union) == ["live", "p"]


async def test_updating_custom_deleted_key_requires_delete_right(
    keys_db: AsyncDatabase[Any],
) -> None:
    service = _keys_service(keys_db, Mode.NO_DELETE)
    with pytest.raises(PolicyError, match="Delete is not among") as caught:
        await service.update(
            "access_custom_key_records",
            {"name": "live"},
            {"$set": {"gone": GONE}},
        )
    assert caught.value.beanie_hint
    row = await keys_db["access_custom_key_records"].find_one({"_id": 1})
    assert row is not None
    assert row["gone"] is None


async def test_default_key_is_free_when_model_uses_custom_key(
    keys_db: AsyncDatabase[Any],
) -> None:
    service = _keys_service(keys_db, Mode.NO_DELETE)
    result = await service.update(
        "access_custom_key_records",
        {"name": "live"},
        {"$set": {"_deleted_at": 1}},
    )
    assert result.affected == 1


async def test_hard_delete_reaches_row_marked_under_custom_key(
    keys_db: AsyncDatabase[Any],
) -> None:
    service = _keys_service(keys_db)
    result = await service.delete(
        "access_custom_key_records", {"name": "dead"}, hard=True
    )
    assert result.affected == 1
    assert await keys_db["access_custom_key_records"].count_documents({}) == 1


async def test_v2_compatibility_uses_deleted_at_key() -> None:
    async with scratch_database("acc_soft_v2") as db:
        await init_on(db, V2CompatRecord, v2_compatibility=True)
        await db["access_v2_compat_records"].insert_many(
            [
                {"name": "live", "deleted_at": None},
                {"name": "dead", "deleted_at": GONE},
            ]
        )
        service = DataService(
            db,
            Policy(mode=Mode.FULL),
            models={"access_v2_compat_records": V2CompatRecord},
        )
        assert _names(await service.find("access_v2_compat_records", {})) == [
            "live"
        ]
        await service.delete("access_v2_compat_records", {"name": "live"})
        row = await db["access_v2_compat_records"].find_one({"name": "live"})
        assert row is not None
        assert row["deleted_at"] is not None
        assert "_deleted_at" not in row


# -------------------------------------------- write guards (delete rights)


@pytest.fixture
async def guard_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_write_guard") as db:
        await init_on(db, SoftNote, PlainNote)
        await db["docs"].insert_many(
            [
                {"n": 1, "tenant": "a", "memo": "of-a"},
                {"n": 3, "tenant": "b", "memo": "of-b"},
            ]
        )
        await db["notes"].insert_many([{"text": "x"}])
        await db["plain_notes"].insert_many([{"text": "x"}])
        yield db


NOTE_MODELS: dict[str, type[Document]] = {
    "notes": SoftNote,
    "plain_notes": PlainNote,
}


async def test_update_touching_deleted_at_needs_delete_right(
    guard_db: AsyncDatabase[Any],
) -> None:
    service = DataService(
        guard_db,
        Policy(mode=Mode.NO_DELETE),
        models=NOTE_MODELS,
    )
    with pytest.raises(PolicyError, match="Delete is not among") as caught_set:
        await service.update(
            "notes", {"text": "x"}, {"$set": {"_deleted_at": "2026-01-01"}}
        )
    assert caught_set.value.beanie_hint
    with pytest.raises(
        PolicyError, match="Delete is not among"
    ) as caught_unset:
        await service.update(
            "notes", {"text": "x"}, {"$unset": {"_deleted_at": ""}}
        )
    assert caught_unset.value.beanie_hint
    row = await guard_db["notes"].find_one({"text": "x"})
    assert row is not None
    assert "_deleted_at" not in row


async def test_role_with_delete_right_may_mark_row(
    guard_db: AsyncDatabase[Any],
) -> None:
    service = DataService(
        guard_db,
        Policy(mode=Mode.FULL),
        models=NOTE_MODELS,
    )
    result = await service.update(
        "notes", {"text": "x"}, {"$set": {"_deleted_at": "2026-01-01"}}
    )
    assert result.affected == 1


async def test_delete_field_is_free_without_soft_delete(
    guard_db: AsyncDatabase[Any],
) -> None:
    service = DataService(
        guard_db, Policy(mode=Mode.NO_DELETE), models=NOTE_MODELS
    )
    result = await service.update(
        "plain_notes", {"text": "x"}, {"$set": {"_deleted_at": "2026-01-01"}}
    )
    assert result.affected == 1


async def test_per_collection_mode_limits_delete(
    guard_db: AsyncDatabase[Any],
) -> None:
    full_but_one = Policy(
        mode=Mode.FULL,
        person=effective(
            [
                AccessRole(
                    name="notes_no_delete",
                    mode=Mode.NO_DELETE,
                    collections=Collections.SELECTED,
                    select=(Name("notes"),),
                    rights={Right.READ, Right.CREATE, Right.EDIT},
                )
            ]
        ),
    )
    service = DataService(guard_db, full_but_one, models=NOTE_MODELS)
    with pytest.raises(PolicyError, match="Delete is not among") as caught:
        await service.delete("notes", {"text": "x"})
    assert caught.value.beanie_hint
    result = await DataService(
        guard_db,
        Policy(mode=Mode.FULL),
        models=NOTE_MODELS,
    ).delete("notes", {"text": "x"})
    assert result.affected == 1


async def test_hard_on_collection_without_soft_delete_is_plain_delete(
    guard_db: AsyncDatabase[Any],
) -> None:
    service = DataService(guard_db, Policy(mode=Mode.FULL), models=NOTE_MODELS)
    result = await service.delete("plain_notes", {"text": "x"}, hard=True)
    assert result.affected == 1


# -------------------------------------------- unmodeled collection delete


@pytest.fixture
async def unmodeled_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_no_model_del") as db:
        await init_on(db, Modeled)
        await db["bare"].insert_many(
            [{"n": 1, "deleted_at": None}, {"n": 2, "deleted_at": "x"}]
        )
        await db["modeled"].insert_many([{"n": 1}, {"n": 2}])
        yield db


def _unmodeled_service(
    db: AsyncDatabase[Any], mode: Mode = Mode.FULL, **options: Any
) -> DataService:
    return DataService(
        db,
        Policy(mode=mode),
        journal=Journal(db),
        models={"modeled": Modeled},
        **options,
    )


async def test_a_collection_without_a_model_is_not_read(
    unmodeled_db: AsyncDatabase[Any],
) -> None:
    with pytest.raises(PolicyError, match="has no model"):
        await _unmodeled_service(unmodeled_db).find("bare", {})


async def test_modeled_collection_without_soft_delete_keeps_plain_delete(
    unmodeled_db: AsyncDatabase[Any],
) -> None:
    result = await _unmodeled_service(unmodeled_db).delete(
        "modeled", {"n": 1}, expected_count=1
    )
    assert result.affected == 1
    assert await unmodeled_db["modeled"].count_documents({}) == 1


# -------------------------------------------- single-row delete binds to _id


async def test_soft_delete_of_one_binds_write_to_counted_id() -> None:
    log = CommandLog()
    async with scratch_database("acc_del_bind_soft", listeners=[log]) as db:
        await init_on(db, Coupon)
        first = (await db["coupons"].insert_one({"k": "x"})).inserted_id
        await db["coupons"].insert_one({"k": "y"})
        service = DataService(
            db,
            Policy(mode=Mode.FULL),
            models={"coupons": Coupon},
        )
        log.clear()
        result = await service.delete("coupons", {"k": "x"})
        assert result.affected == 1
        updates = [
            cmd
            for name, cmd in zip(log.names, log.commands, strict=True)
            if name == "update"
        ]
        assert len(updates) == 1
        query = updates[0]["updates"][0]["q"]
        assert query == {
            "$and": [
                {"$and": [{"_id": {"$in": [first]}}, {"k": "x"}]},
                {"_deleted_at": None},
            ]
        }
        marked = await db["coupons"].find_one({"k": "x"})
        assert marked is not None
        assert marked["_deleted_at"] is not None
        untouched = await db["coupons"].find_one({"k": "y"})
        assert untouched is not None
        assert "_deleted_at" not in untouched


async def test_hard_delete_of_one_binds_write_to_counted_id() -> None:
    log = CommandLog()
    async with scratch_database("acc_del_bind_hard", listeners=[log]) as db:
        await init_on(db, Modeled)
        first = (await db["modeled"].insert_one({"k": "x"})).inserted_id
        await db["modeled"].insert_one({"k": "y"})
        service = DataService(
            db, Policy(mode=Mode.FULL), models={"modeled": Modeled}
        )
        log.clear()
        result = await service.delete("modeled", {"k": "x"})
        assert result.affected == 1
        deletes = [
            cmd
            for name, cmd in zip(log.names, log.commands, strict=True)
            if name == "delete"
        ]
        assert len(deletes) == 1
        query = deletes[0]["deletes"][0]["q"]
        assert query == {"$and": [{"_id": {"$in": [first]}}, {"k": "x"}]}
        assert await db["modeled"].count_documents({"k": "x"}) == 0
        assert await db["modeled"].count_documents({"k": "y"}) == 1
