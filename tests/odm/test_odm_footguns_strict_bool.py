"""Regression tests for ODM strict boolean flags, id mutation guards, and query bool refusal.

Covers:
- U3b-204: Strict `bool` enforcement on `hard=`, `ignore_revision=`,
  `allow_index_dropping=`, and `skip_indexes=` across async and sync ODM paths
  (including soft-delete and non-soft-delete models, revisioned and
  non-revisioned models, `replace_many`, and bool `True`/`False` controls).
- U3b-002: Refusing `_id` / `id` mutation in `doc.set(...)` and `doc.update(...)`
  (direct, mixed, same-value, `$unset`, `$rename`, pipeline) so in-memory
  `self.id` is never corrupted and arbitrary `_id` types still work.
- U3b-005: Raising `UsageError` with an `await` hint when `bool(...)` is called
  on async query objects (`FindOne`, `FindMany`, `UpdateOne`, `UpdateMany`,
  `DeleteOne`, `DeleteMany`, `ReplaceOne`, `AggregationQuery`), while keeping
  `beanie.sync.run` working cleanly.
"""

import contextlib
from typing import Any

import pytest
from bson import ObjectId

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    BeanieError,
    DocumentNotFoundError,
    RevisionConflictError,
    UsageError,
)
from beanie.fields import DeleteRules, Link
from beanie.sync import run, stop
from tests.support.database import init, init_on

pytestmark = pytest.mark.feature


class SoftNote(Document):
    title: str

    class Settings:
        use_soft_delete = True


class LinkedNote(Document):
    label: str

    class Settings:
        use_soft_delete = True


class NoteFolder(Document):
    name: str
    item: Link[LinkedNote]

    class Settings:
        use_soft_delete = True


class VersionedNote(Document):
    title: str

    class Settings:
        use_revision = True
        use_state_management = True


class IndexedNote(Document):
    slug: str


class TrackedItem(Document):
    title: str
    quantity: int = 0


class StringIdItem(Document):
    id: str
    title: str


NON_BOOL_VALUES: list[Any] = [
    "false",
    "False",
    "no",
    "0",
    "true",
    1,
    0,
    None,
    [False],
]


def _assert_bool_flag_error(exc: UsageError, flag_name: str) -> None:
    message = str(exc)
    assert f"{flag_name}=" in message
    assert "true or false" in message.lower()
    assert exc.beanie_hint is not None
    assert flag_name in exc.beanie_hint


def _assert_id_mutation_error(exc: UsageError) -> None:
    message = str(exc).lower()
    assert "_id" in message or "id" in message
    assert exc.beanie_hint is not None
    hint = exc.beanie_hint.lower()
    assert "_id" in hint or "id" in hint


def _assert_query_bool_error(exc: UsageError, query: Any) -> None:
    message = str(exc).lower()
    assert (
        type(query).__name__.lower() in message
        or "query" in message
        or "truth" in message
    )
    assert exc.beanie_hint is not None
    assert "await" in exc.beanie_hint.lower()


@pytest.mark.parametrize("bad_hard", NON_BOOL_VALUES)
async def test_delete_hard_rejects_non_bool_across_async_paths(
    bad_hard: Any,
) -> None:
    async with init(SoftNote, LinkedNote, NoteFolder, TrackedItem) as db:
        note = await SoftNote(title="keep-me").insert()
        linked = await LinkedNote(label="linked-keep").insert()
        folder = await NoteFolder(name="folder", item=linked).insert()
        plain = await TrackedItem(title="plain-keep", quantity=2).insert()

        with pytest.raises(UsageError) as exc_doc:
            await note.delete(hard=bad_hard)
        _assert_bool_flag_error(exc_doc.value, "hard")

        async with BulkWriter() as writer:
            with pytest.raises(UsageError) as exc_bulk:
                await note.delete(hard=bad_hard, bulk_writer=writer)
            _assert_bool_flag_error(exc_bulk.value, "hard")

        with pytest.raises(UsageError) as exc_cascade:
            await folder.delete(
                link_rule=DeleteRules.DELETE_LINKS,
                hard=bad_hard,
            )
        _assert_bool_flag_error(exc_cascade.value, "hard")

        with pytest.raises(UsageError) as exc_find_del:
            await SoftNote.find(SoftNote.id == note.id).delete(hard=bad_hard)
        _assert_bool_flag_error(exc_find_del.value, "hard")

        with pytest.raises(UsageError) as exc_find_del_many:
            await SoftNote.find(SoftNote.id == note.id).delete_many(
                hard=bad_hard
            )
        _assert_bool_flag_error(exc_find_del_many.value, "hard")

        with pytest.raises(UsageError) as exc_one_del:
            await SoftNote.find_one(SoftNote.id == note.id).delete(
                hard=bad_hard
            )
        _assert_bool_flag_error(exc_one_del.value, "hard")

        with pytest.raises(UsageError) as exc_one_del_one:
            await SoftNote.find_one(SoftNote.id == note.id).delete_one(
                hard=bad_hard
            )
        _assert_bool_flag_error(exc_one_del_one.value, "hard")

        with pytest.raises(UsageError) as exc_del_all:
            await SoftNote.delete_all(hard=bad_hard)
        _assert_bool_flag_error(exc_del_all.value, "hard")

        # Non-soft-delete model must also reject non-bool hard=
        with pytest.raises(UsageError) as exc_plain_doc:
            await plain.delete(hard=bad_hard)
        _assert_bool_flag_error(exc_plain_doc.value, "hard")

        with pytest.raises(UsageError) as exc_plain_find:
            await TrackedItem.find(TrackedItem.id == plain.id).delete(
                hard=bad_hard
            )
        _assert_bool_flag_error(exc_plain_find.value, "hard")

        with pytest.raises(UsageError) as exc_plain_one:
            await TrackedItem.find_one(TrackedItem.id == plain.id).delete(
                hard=bad_hard
            )
        _assert_bool_flag_error(exc_plain_one.value, "hard")

        with pytest.raises(UsageError) as exc_plain_all:
            await TrackedItem.delete_all(hard=bad_hard)
        _assert_bool_flag_error(exc_plain_all.value, "hard")

        raw_note = await db.database[
            SoftNote.beanie_model.collection_name
        ].find_one({"_id": note.id})
        assert raw_note is not None
        assert raw_note.get("_deleted_at") is None

        raw_linked = await db.database[
            LinkedNote.beanie_model.collection_name
        ].find_one({"_id": linked.id})
        assert raw_linked is not None
        assert raw_linked.get("_deleted_at") is None

        raw_plain = await db.database[
            TrackedItem.beanie_model.collection_name
        ].find_one({"_id": plain.id})
        assert raw_plain is not None

        # Controls: bool False soft-deletes, bool True hard-deletes
        await note.delete(hard=False)
        marked = await db.database[
            SoftNote.beanie_model.collection_name
        ].find_one({"_id": note.id})
        assert marked is not None
        assert marked.get("_deleted_at") is not None

        await note.delete(hard=True)
        gone = await db.database[
            SoftNote.beanie_model.collection_name
        ].find_one({"_id": note.id})
        assert gone is None


def test_delete_hard_rejects_non_bool_via_sync_bridge() -> None:
    bad_false: Any = "false"
    bad_no: Any = "no"
    bad_one: Any = 1
    bad_zero: Any = "0"

    async def _setup() -> tuple[Any, SoftNote]:
        cm = init(SoftNote)
        db = await cm.__aenter__()
        note = await SoftNote(title="sync-keep").insert()
        return (cm, db), note

    cm: Any = None
    try:
        (cm, db), note = run(_setup())

        with pytest.raises(UsageError) as exc_doc:
            run(note.delete(hard=bad_false))
        _assert_bool_flag_error(exc_doc.value, "hard")

        with pytest.raises(UsageError) as exc_find:
            run(SoftNote.find(SoftNote.id == note.id).delete(hard=bad_no))
        _assert_bool_flag_error(exc_find.value, "hard")

        with pytest.raises(UsageError) as exc_one:
            run(SoftNote.find_one(SoftNote.id == note.id).delete(hard=bad_one))
        _assert_bool_flag_error(exc_one.value, "hard")

        with pytest.raises(UsageError) as exc_all:
            run(SoftNote.delete_all(hard=bad_zero))
        _assert_bool_flag_error(exc_all.value, "hard")

        raw = run(
            db.database[SoftNote.beanie_model.collection_name].find_one(
                {"_id": note.id}
            )
        )
        assert raw is not None
        assert raw.get("_deleted_at") is None
    finally:
        if cm is not None:
            run(cm.__aexit__(None, None, None))
        stop()


@pytest.mark.parametrize("bad_flag", ["false", "no", 1, 0, None])
async def test_ignore_revision_rejects_non_bool_across_write_paths(
    bad_flag: Any,
) -> None:
    async with init(VersionedNote, TrackedItem):
        doc = await VersionedNote(title="v1").insert()
        fresh = await VersionedNote.get(doc.id)
        assert fresh is not None
        fresh.title = "v2"
        await fresh.save()

        doc.title = "stale-write"
        with pytest.raises(UsageError) as exc_save:
            await doc.save(ignore_revision=bad_flag)
        _assert_bool_flag_error(exc_save.value, "ignore_revision")

        with pytest.raises(UsageError) as exc_replace:
            await doc.replace(ignore_revision=bad_flag)
        _assert_bool_flag_error(exc_replace.value, "ignore_revision")

        with pytest.raises(UsageError) as exc_changes:
            await doc.save_changes(ignore_revision=bad_flag)
        _assert_bool_flag_error(exc_changes.value, "ignore_revision")

        with pytest.raises(UsageError) as exc_replace_many:
            await VersionedNote.replace_many([doc], ignore_revision=bad_flag)
        _assert_bool_flag_error(exc_replace_many.value, "ignore_revision")

        doc_for_update = await VersionedNote.get(doc.id)
        assert doc_for_update is not None
        with pytest.raises(UsageError) as exc_update:
            await doc_for_update.update(
                {"$set": {"title": "bad-update"}},
                ignore_revision=bad_flag,
            )
        _assert_bool_flag_error(exc_update.value, "ignore_revision")

        stored = await VersionedNote.get(doc.id)
        assert stored is not None
        assert stored.title == "v2"

        # Non-revision model must also reject non-bool ignore_revision=
        plain = await TrackedItem(title="plain-v1", quantity=1).insert()
        plain.title = "plain-v2"
        with pytest.raises(UsageError) as exc_plain_save:
            await plain.save(ignore_revision=bad_flag)
        _assert_bool_flag_error(exc_plain_save.value, "ignore_revision")

        with pytest.raises(UsageError) as exc_plain_replace:
            await plain.replace(ignore_revision=bad_flag)
        _assert_bool_flag_error(exc_plain_replace.value, "ignore_revision")

        with pytest.raises(UsageError) as exc_plain_update:
            await plain.update(
                {"$set": {"title": "plain-bad"}},
                ignore_revision=bad_flag,
            )
        _assert_bool_flag_error(exc_plain_update.value, "ignore_revision")

        with pytest.raises(UsageError) as exc_plain_replace_many:
            await TrackedItem.replace_many([plain], ignore_revision=bad_flag)
        _assert_bool_flag_error(
            exc_plain_replace_many.value, "ignore_revision"
        )

        # Controls: bool False enforces revision, bool True overwrites
        with pytest.raises(RevisionConflictError):
            await doc.save(ignore_revision=False)

        await doc.save(ignore_revision=True)
        overwritten = await VersionedNote.get(doc.id)
        assert overwritten is not None
        assert overwritten.title == "stale-write"


def test_ignore_revision_rejects_non_bool_via_sync_bridge() -> None:
    bad_false: Any = "false"
    bad_no: Any = "no"

    async def _setup() -> tuple[Any, VersionedNote]:
        cm = init(VersionedNote)
        await cm.__aenter__()
        doc = await VersionedNote(title="v1").insert()
        fresh = await VersionedNote.get(doc.id)
        assert fresh is not None
        fresh.title = "v2"
        await fresh.save()
        return cm, doc

    cm: Any = None
    try:
        cm, stale = run(_setup())
        stale.title = "stale-sync"

        with pytest.raises(UsageError) as exc_save:
            run(stale.save(ignore_revision=bad_false))
        _assert_bool_flag_error(exc_save.value, "ignore_revision")

        with pytest.raises(UsageError) as exc_replace:
            run(stale.replace(ignore_revision=bad_no))
        _assert_bool_flag_error(exc_replace.value, "ignore_revision")

        stored = run(VersionedNote.get(stale.id))
        assert stored is not None
        assert stored.title == "v2"
    finally:
        if cm is not None:
            run(cm.__aexit__(None, None, None))
        stop()


@pytest.mark.parametrize("bad_flag", ["false", 1, 0, None])
async def test_init_beanie_index_flags_reject_non_bool(
    bad_flag: Any,
) -> None:
    async with init(IndexedNote) as db:
        collection = db.database[IndexedNote.beanie_model.collection_name]
        await collection.create_index("legacy", name="legacy_1")

        with pytest.raises(UsageError) as exc_drop:
            await init_on(
                db.database, IndexedNote, allow_index_dropping=bad_flag
            )
        _assert_bool_flag_error(exc_drop.value, "allow_index_dropping")

        indexes = await collection.index_information()
        assert "legacy_1" in indexes

        with pytest.raises(UsageError) as exc_skip:
            await init_on(db.database, IndexedNote, skip_indexes=bad_flag)
        _assert_bool_flag_error(exc_skip.value, "skip_indexes")

        # Controls: bool False keeps index, skip_indexes True/False succeed,
        # and bool True drops the undeclared index.
        await init_on(db.database, IndexedNote, skip_indexes=True)
        await init_on(db.database, IndexedNote, skip_indexes=False)
        await init_on(db.database, IndexedNote, allow_index_dropping=False)
        assert "legacy_1" in await collection.index_information()

        await init_on(db.database, IndexedNote, allow_index_dropping=True)
        assert "legacy_1" not in await collection.index_information()


async def test_document_set_and_update_refuse_id_mutation() -> None:
    async with init(TrackedItem, StringIdItem) as db:
        item = await TrackedItem(title="alpha", quantity=1).insert()
        original_id = item.id
        other_id = ObjectId()

        with pytest.raises(UsageError) as exc_set_id:
            await item.set({"id": other_id})
        _assert_id_mutation_error(exc_set_id.value)

        with pytest.raises(UsageError) as exc_set_same_id:
            await item.set({"id": original_id})
        _assert_id_mutation_error(exc_set_same_id.value)

        with pytest.raises(UsageError) as exc_set_oid:
            await item.set({"_id": other_id})
        _assert_id_mutation_error(exc_set_oid.value)

        with pytest.raises(UsageError) as exc_set_same_oid:
            await item.set({"_id": original_id})
        _assert_id_mutation_error(exc_set_same_oid.value)

        with pytest.raises(UsageError) as exc_set_ref:
            await item.set({TrackedItem.id: other_id})
        _assert_id_mutation_error(exc_set_ref.value)

        with pytest.raises(UsageError) as exc_upd_set_id:
            await item.update({"$set": {"id": other_id}})
        _assert_id_mutation_error(exc_upd_set_id.value)

        with pytest.raises(UsageError) as exc_upd_mixed:
            await item.update({"$set": {"title": "changed", "id": other_id}})
        _assert_id_mutation_error(exc_upd_mixed.value)

        with pytest.raises(UsageError) as exc_upd_set_oid:
            await item.update({"$set": {"_id": other_id}})
        _assert_id_mutation_error(exc_upd_set_oid.value)

        with pytest.raises(UsageError) as exc_upd_unset_id:
            await item.update({"$unset": {"id": ""}})
        _assert_id_mutation_error(exc_upd_unset_id.value)

        with pytest.raises(UsageError) as exc_upd_unset_oid:
            await item.update({"$unset": {"_id": ""}})
        _assert_id_mutation_error(exc_upd_unset_oid.value)

        with pytest.raises(UsageError) as exc_rename_id:
            await item.update({"$rename": {"title": "id"}})
        _assert_id_mutation_error(exc_rename_id.value)

        with pytest.raises(UsageError) as exc_rename_oid:
            await item.update({"$rename": {"title": "_id"}})
        _assert_id_mutation_error(exc_rename_oid.value)

        pipeline: Any = [{"$set": {"id": other_id}}]
        with pytest.raises(UsageError) as exc_upd_pipe:
            await item.update(pipeline)
        _assert_id_mutation_error(exc_upd_pipe.value)

        unset_str_pipe: Any = [{"$unset": "_id"}]
        with pytest.raises(UsageError) as exc_unset_str:
            await item.update(unset_str_pipe)
        _assert_id_mutation_error(exc_unset_str.value)

        unset_list_pipe: Any = [{"$unset": ["id"]}]
        with pytest.raises(UsageError) as exc_unset_list:
            await item.update(unset_list_pipe)
        _assert_id_mutation_error(exc_unset_list.value)

        # Non-id pipeline $unset and non-mapping stage/expression pass through
        # refuse_id_mutation without false positives.
        noop_unset_pipe: Any = [{"$unset": ["unused_field"]}]
        await item.update(noop_unset_pipe)
        bad_stage_pipe: Any = [{"$project": 1}]
        with pytest.raises(BeanieError):
            await item.update(bad_stage_pipe)
        bad_expr: Any = "not-an-update"
        with pytest.raises(UsageError):
            await item.update(bad_expr)

        # In-memory id and stored row are untouched (mixed update did not write
        # "changed", no rogue "id" key), and saving again keeps row count at 1.
        assert item.id == original_id
        raw = await db.database[
            TrackedItem.beanie_model.collection_name
        ].find_one({"_id": original_id})
        assert raw is not None
        assert "id" not in raw
        assert raw["title"] == "alpha"

        item.title = "beta"
        await item.save()
        total = await db.database[
            TrackedItem.beanie_model.collection_name
        ].count_documents({})
        assert total == 1

        # Custom string _id type continues to work for normal reads/writes,
        # while still refusing id mutation.
        custom = await StringIdItem(id="custom-key", title="initial").insert()
        found = await StringIdItem.find_one(StringIdItem.id == "custom-key")
        assert found is not None
        assert found.id == "custom-key"
        await custom.set({"title": "updated"})
        assert custom.title == "updated"
        assert custom.id == "custom-key"

        with pytest.raises(UsageError) as exc_custom:
            await custom.set({"id": "another-key"})
        _assert_id_mutation_error(exc_custom.value)
        assert custom.id == "custom-key"


def test_document_set_refuses_id_mutation_via_sync_bridge() -> None:
    async def _setup() -> tuple[Any, TrackedItem]:
        cm = init(TrackedItem)
        await cm.__aenter__()
        item = await TrackedItem(title="sync-alpha").insert()
        return cm, item

    cm: Any = None
    try:
        cm, item = run(_setup())
        original_id = item.id

        with pytest.raises(UsageError) as exc:
            run(item.set({"id": ObjectId()}))
        _assert_id_mutation_error(exc.value)
        assert item.id == original_id
    finally:
        if cm is not None:
            run(cm.__aexit__(None, None, None))
        stop()


async def test_async_query_bool_raises_usage_error_with_await_hint() -> None:
    async with init(TrackedItem):
        find_one_q = TrackedItem.find_one(TrackedItem.title == "missing")
        find_many_q = TrackedItem.find(TrackedItem.title == "missing")
        agg_q = TrackedItem.aggregate([{"$match": {"title": "missing"}}])

        for read_query in (find_one_q, find_many_q, agg_q):
            with pytest.raises(UsageError) as exc:
                bool(read_query)
            _assert_query_bool_error(exc.value, read_query)

        update_one_q = TrackedItem.find_one(
            TrackedItem.title == "missing"
        ).update({"$set": {"quantity": 1}})
        update_many_q = TrackedItem.find(
            TrackedItem.title == "missing"
        ).update({"$set": {"quantity": 1}})
        delete_one_q = TrackedItem.find_one(
            TrackedItem.title == "missing"
        ).delete()
        delete_many_q = TrackedItem.find(
            TrackedItem.title == "missing"
        ).delete()
        replace_one_q = TrackedItem.find_one(
            TrackedItem.title == "missing"
        ).replace_one(TrackedItem(title="replacement"))

        for write_query in (
            update_one_q,
            update_many_q,
            delete_one_q,
            delete_many_q,
            replace_one_q,
        ):
            try:
                with pytest.raises(UsageError) as exc:
                    bool(write_query)
                _assert_query_bool_error(exc.value, write_query)
            finally:
                with contextlib.suppress(DocumentNotFoundError):
                    await write_query


def test_sync_bridge_executes_queries_with_bool_guard() -> None:
    async def _setup() -> Any:
        cm = init(TrackedItem)
        await cm.__aenter__()
        await TrackedItem(title="present", quantity=3).insert()
        return cm

    cm: Any = None
    try:
        cm = run(_setup())
        found = run(TrackedItem.find_one(TrackedItem.title == "present"))
        assert found is not None
        assert found.quantity == 3

        many = run(TrackedItem.find(TrackedItem.title == "present").to_list())
        assert len(many) == 1
    finally:
        if cm is not None:
            run(cm.__aexit__(None, None, None))
        stop()
