"""Error context across write gates, remembered databases, wrapped driver calls,
and the complete table of error families carrying place attributes.
"""

import ast
import pathlib
from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any

import pymongo
import pymongo.errors
import pytest

import beanie
from beanie import Document, View
from beanie._odm.queries.linked_write import Selection
from beanie._odm.utils.error_context import with_place
from beanie._odm.utils.parsing import parse_obj
from beanie.exceptions import (
    BeanieError,
    DocumentNotFoundError,
    ExternalError,
    StateManagementOffError,
    StateNotSavedError,
    StatePreviousOffError,
    UsageError,
)
from beanie.fields import FileRule, Link, StoredFile
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature

BAD_FILTER = {"$bogus": 1}
SOURCE_ROOT = pathlib.Path(beanie.__file__).parent
DRIVER_HINT = (
    "The database or the driver refused the call. "
    "The error of the driver is in __cause__."
)


class UniqueTicket(Document):
    code: str = "default"

    class Settings:
        name = "error_sites_tickets"
        indexes = [pymongo.IndexModel([("code", 1)], unique=True)]


class TrackedRecord(Document):
    code: str = "default"

    class Settings:
        name = "error_sites_tracked"
        use_revision = True
        use_state_management = True
        indexes = [pymongo.IndexModel([("code", 1)], unique=True)]


class CurrentOnlyRecord(Document):
    code: str = "default"

    class Settings:
        name = "error_sites_current_only"
        use_state_management = True
        state_management_save_previous = False


class StatelessRecord(Document):
    code: str = "default"

    class Settings:
        name = "error_sites_stateless"
        use_state_management = False


class RecordOwner(Document):
    target: Link[TrackedRecord] | None = None

    class Settings:
        name = "error_sites_owners"


class GadgetItem(Document):
    code: str = "default"

    class Settings:
        name = "error_sites_gadgets"
        indexes = [pymongo.IndexModel([("code", 1)], unique=True)]


class FamilyEntry(Document):
    quantity: int = 0
    avatar: Annotated[StoredFile, FileRule(max_size=100)] = StoredFile()

    class Settings:
        name = "error_sites_family_entries"
        use_state_management = True


class FamilyRoot(Document):
    class Settings:
        name = "error_sites_family_root"
        is_root = True


def _make_family_view(threshold: int) -> type[View]:
    class FamilyEntryView(View):
        quantity: int

        class Settings:
            name = "error_sites_family_view"
            source = FamilyEntry
            pipeline = [{"$match": {"quantity": {"$gt": threshold}}}]

    return FamilyEntryView


def _place(error: BeanieError) -> tuple[Any, Any, Any]:
    return (error.database, error.collection, error.document_id)


async def _expect_beanie_error(coro: Any) -> BeanieError:
    with pytest.raises(BeanieError) as caught:
        await coro
    return caught.value


# ---- insert / save / upsert write-gate place --------------------------------


@pytest.mark.parametrize("method", ["insert", "save"])
async def test_duplicate_insert_and_save_name_place_with_id(
    method: str,
) -> None:
    async with init(UniqueTicket) as database:
        await UniqueTicket(code="alpha").insert()
        second = UniqueTicket(code="alpha")
        with pytest.raises(pymongo.errors.DuplicateKeyError) as caught:
            await getattr(second, method)()
        error = caught.value
        assert isinstance(error, ExternalError)
        assert (str(error), error.beanie_hint) == (
            "duplicate key (code 11000)",
            DRIVER_HINT,
        )
        assert _place(error) == (
            database.name,
            "error_sites_tickets",
            second.id,
        )


async def test_duplicate_insert_in_session_names_place_with_id() -> None:
    async with init(UniqueTicket) as database:
        await UniqueTicket(code="alpha").insert()
        second = UniqueTicket(code="alpha")
        async with database.client.start_session() as session:
            with pytest.raises(pymongo.errors.DuplicateKeyError) as caught:
                await second.insert(session=session)
        error = caught.value
        assert isinstance(error, ExternalError)
        assert (str(error), error.beanie_hint) == (
            "duplicate key (code 11000)",
            DRIVER_HINT,
        )
        assert _place(error) == (
            database.name,
            "error_sites_tickets",
            second.id,
        )


async def test_upsert_update_of_new_document_names_place_with_id() -> None:
    async with init(UniqueTicket) as database:
        await UniqueTicket(code="alpha").insert()
        second = UniqueTicket(code="alpha")
        with pytest.raises(pymongo.errors.DuplicateKeyError) as caught:
            await second.update({"$set": {"code": "alpha"}}, upsert=True)
        error = caught.value
        assert isinstance(error, ExternalError)
        assert (str(error), error.beanie_hint) == (
            "duplicate key (code 11000)",
            DRIVER_HINT,
        )
        assert _place(error) == (
            database.name,
            "error_sites_tickets",
            second.id,
        )


# ---- remembered database on query objects -----------------------------------


async def test_query_iteration_names_remembered_database() -> None:
    async with (
        scratch_database("rem_first") as first,
        scratch_database("rem_second") as second,
    ):
        await init_on(first, UniqueTicket)
        query = UniqueTicket.find(BAD_FILTER)
        await init_on(second, UniqueTicket)
        with pytest.raises(BeanieError) as caught:
            async for _ in query:
                pass
        error = caught.value
        assert (str(error), error.beanie_hint) == (
            "operation failed (code 2)",
            DRIVER_HINT,
        )
        assert (error.database, error.collection) == (
            first.name,
            "error_sites_tickets",
        )


async def test_aggregation_cursor_names_remembered_database() -> None:
    async with (
        scratch_database("rem_agg_first") as first,
        scratch_database("rem_agg_second") as second,
    ):
        await init_on(first, UniqueTicket)
        query = UniqueTicket.aggregate([{"$bogus": {}}])
        await init_on(second, UniqueTicket)
        with pytest.raises(BeanieError) as caught:
            async for _ in query:
                pass
        error = caught.value
        assert (str(error), error.beanie_hint) == (
            "operation failed (code 40324)",
            DRIVER_HINT,
        )
        assert (error.database, error.collection) == (
            first.name,
            "error_sites_tickets",
        )


async def test_to_list_and_count_name_remembered_database() -> None:
    async with (
        scratch_database("rem_list_first") as first,
        scratch_database("rem_list_second") as second,
    ):
        await init_on(first, UniqueTicket)
        list_query = UniqueTicket.find(BAD_FILTER)
        count_query = UniqueTicket.find(BAD_FILTER)
        await init_on(second, UniqueTicket)

        for call in (list_query.to_list(), count_query.count()):
            error = await _expect_beanie_error(call)
            assert (str(error), error.beanie_hint) == (
                "operation failed (code 2)",
                DRIVER_HINT,
            )
            assert (error.database, error.collection) == (
                first.name,
                "error_sites_tickets",
            )


async def test_update_write_gate_names_remembered_database() -> None:
    async with (
        scratch_database("rem_upd_first") as first,
        scratch_database("rem_upd_second") as second,
    ):
        await init_on(first, UniqueTicket)
        await UniqueTicket(code="alpha").insert()
        await UniqueTicket(code="beta").insert()
        query = UniqueTicket.find_one({"code": "beta"}).update(
            {"$set": {"code": "alpha"}}
        )
        await init_on(second, UniqueTicket)
        error = await _expect_beanie_error(query)
        assert (str(error), error.beanie_hint) == (
            "duplicate key (code 11000)",
            DRIVER_HINT,
        )
        assert (error.database, error.collection) == (
            first.name,
            "error_sites_tickets",
        )


# ---- individual ODM error sites ---------------------------------------------


@pytest.fixture
async def sites_db() -> AsyncIterator[Any]:
    async with init(
        TrackedRecord,
        StatelessRecord,
        RecordOwner,
        CurrentOnlyRecord,
    ) as test_db:
        yield test_db.database


async def test_insert_many_names_database_and_collection(
    sites_db: Any,
) -> None:
    error = await _expect_beanie_error(
        TrackedRecord.insert_many(
            [TrackedRecord(code="dup"), TrackedRecord(code="dup")]
        )
    )
    assert (str(error), error.beanie_hint) == (
        "bulk write failed (code 65)",
        DRIVER_HINT,
    )
    assert (error.database, error.collection) == (
        sites_db.name,
        "error_sites_tracked",
    )


async def test_replace_many_error_sites_carry_place(sites_db: Any) -> None:
    item = await TrackedRecord(code="alpha").insert()
    dup_err = await _expect_beanie_error(
        TrackedRecord.replace_many([item, item])
    )
    assert dup_err.document_id == item.id
    assert str(dup_err) == f"The TrackedRecord {item.id} is in the list twice"
    assert dup_err.beanie_hint == "Put each document in the list once."

    stale = await TrackedRecord.get(item.id)
    assert stale is not None
    item.code = "beta"
    await item.save()
    rev_err = await _expect_beanie_error(TrackedRecord.replace_many([stale]))
    assert _place(rev_err) == (sites_db.name, "error_sites_tracked", item.id)
    assert rev_err.beanie_hint == (
        "Load the document again (get()), apply your change to the fresh "
        "copy and save it, or pass ignore_revision=True to write over the "
        "other change."
    )

    await sites_db["error_sites_tracked"].delete_many({})
    missing_err = await _expect_beanie_error(
        TrackedRecord.replace_many([item])
    )
    assert _place(missing_err) == (
        sites_db.name,
        "error_sites_tracked",
        item.id,
    )
    assert missing_err.beanie_hint == (
        "Check that the id is stored in this collection (pass "
        "with_deleted=True for a soft-deleted row), or use insert_many for "
        "new documents."
    )


async def test_document_lifecycle_sites_carry_place(sites_db: Any) -> None:
    unsaved = TrackedRecord(code="unsaved")
    with pytest.raises(BeanieError) as ref_caught:
        unsaved.to_ref()
    assert (ref_caught.value.database, ref_caught.value.collection) == (
        sites_db.name,
        "error_sites_tracked",
    )
    assert (
        str(ref_caught.value)
        == "Can not create the reference of a TrackedRecord without id: "
        "it is not saved yet."
    )

    refresh_no_id = await _expect_beanie_error(unsaved.refresh())
    assert (refresh_no_id.database, refresh_no_id.collection) == (
        sites_db.name,
        "error_sites_tracked",
    )
    assert str(refresh_no_id) == "a document without an id cannot refresh"

    replace_no_id = await _expect_beanie_error(unsaved.replace())
    assert (replace_no_id.database, replace_no_id.collection) == (
        sites_db.name,
        "error_sites_tracked",
    )
    assert str(replace_no_id) == "Document must have an id"

    delete_no_id = await _expect_beanie_error(unsaved.delete())
    assert (delete_no_id.database, delete_no_id.collection) == (
        sites_db.name,
        "error_sites_tracked",
    )
    assert (
        delete_no_id.beanie_hint
        == "Call insert() or save() first before calling delete()."
    )

    replace_none = await _expect_beanie_error(
        TrackedRecord.find_one({"code": "missing"}).replace_one(
            TrackedRecord(code="other")
        )
    )
    assert (replace_none.database, replace_none.collection) == (
        sites_db.name,
        "error_sites_tracked",
    )
    assert str(replace_none) == "replace_one matched no TrackedRecord document"


async def test_missing_row_on_refresh_replace_and_fetch_all_links(
    sites_db: Any,
) -> None:
    item = await TrackedRecord(code="alpha").insert()
    owner = await RecordOwner(target=item).insert()
    loaded_owner = await RecordOwner.get(owner.id)
    assert loaded_owner is not None
    await sites_db["error_sites_tracked"].delete_many({})
    await sites_db["error_sites_owners"].delete_many({})

    with pytest.raises(DocumentNotFoundError) as refresh_caught:
        await item.refresh()
    refresh_err = refresh_caught.value
    assert (str(refresh_err), refresh_err.beanie_hint) == (
        f"the TrackedRecord {item.id} is not in the collection",
        "It was deleted, or it was never saved: insert() it again, or use "
        "save(), which inserts a missing document.",
    )
    assert _place(refresh_err) == (
        sites_db.name,
        "error_sites_tracked",
        item.id,
    )

    with pytest.raises(DocumentNotFoundError) as replace_caught:
        await item.replace()
    replace_err = replace_caught.value
    assert (str(replace_err), replace_err.beanie_hint) == (
        f"the TrackedRecord {item.id} is not in the collection",
        "It was deleted, or it was never saved: insert() it again, or use "
        "save(), which inserts a missing document.",
    )
    assert _place(replace_err) == (
        sites_db.name,
        "error_sites_tracked",
        item.id,
    )

    with pytest.raises(DocumentNotFoundError) as links_caught:
        await loaded_owner.fetch_all_links()
    links_err = links_caught.value
    assert (str(links_err), links_err.beanie_hint) == (
        f"fetch_all_links(): the row of this RecordOwner ({owner.id}) is not "
        "found. If it is marked as deleted (soft delete), pass "
        "with_deleted=True.",
        "Pass with_deleted=True if the row is soft deleted, otherwise insert "
        "the document first.",
    )
    assert _place(links_err) == (
        sites_db.name,
        "error_sites_owners",
        owner.id,
    )


async def test_state_error_sites_carry_place(sites_db: Any) -> None:
    stateless = await StatelessRecord(code="alpha").insert()
    with pytest.raises(StateManagementOffError) as off_err:
        stateless.beanie_state.changes()
    assert (str(off_err.value), off_err.value.beanie_hint) == (
        "State management is turned off for this document",
        "Set use_state_management = True in the Settings of the class.",
    )
    assert _place(off_err.value) == (
        sites_db.name,
        "error_sites_stateless",
        stateless.id,
    )

    unsaved = TrackedRecord(code="alpha")
    with pytest.raises(StateNotSavedError) as unsaved_err:
        unsaved.beanie_state.changes()
    assert (unsaved_err.value.database, unsaved_err.value.collection) == (
        sites_db.name,
        "error_sites_tracked",
    )
    assert (str(unsaved_err.value), unsaved_err.value.beanie_hint) == (
        "No state was saved",
        "Load the document from the database or save it first; the state is "
        "taken then.",
    )

    current_only = await CurrentOnlyRecord(code="alpha").insert()
    with pytest.raises(StatePreviousOffError) as prev_err:
        current_only.beanie_state.previous_changes()
    assert (str(prev_err.value), prev_err.value.beanie_hint) == (
        "This document's state management has save_previous turned off, so "
        "there is no previous snapshot to compare against",
        "Set state_management_save_previous = True in the Settings of the "
        "class.",
    )
    assert _place(prev_err.value) == (
        sites_db.name,
        "error_sites_current_only",
        current_only.id,
    )


async def test_duplicate_write_sites_carry_place(sites_db: Any) -> None:
    await TrackedRecord(code="alpha").insert()
    second = TrackedRecord(code="alpha")
    with pytest.raises(pymongo.errors.DuplicateKeyError) as insert_caught:
        await second.insert()
    insert_err = insert_caught.value
    assert isinstance(insert_err, ExternalError)
    assert (str(insert_err), insert_err.beanie_hint) == (
        "duplicate key (code 11000)",
        DRIVER_HINT,
    )
    assert _place(insert_err) == (
        sites_db.name,
        "error_sites_tracked",
        second.id,
    )

    with pytest.raises(pymongo.errors.DuplicateKeyError) as save_caught:
        await TrackedRecord(code="alpha").save()
    save_err = save_caught.value
    assert isinstance(save_err, ExternalError)
    assert (str(save_err), save_err.beanie_hint) == (
        "duplicate key (code 11000)",
        DRIVER_HINT,
    )
    assert save_err.database == sites_db.name
    assert save_err.collection == "error_sites_tracked"
    assert save_err.document_id is not None

    other = await TrackedRecord(code="beta").insert()
    other.code = "alpha"
    with pytest.raises(pymongo.errors.DuplicateKeyError) as replace_caught:
        await other.replace()
    replace_err = replace_caught.value
    assert isinstance(replace_err, ExternalError)
    assert (str(replace_err), replace_err.beanie_hint) == (
        "duplicate key (code 11000)",
        DRIVER_HINT,
    )
    assert _place(replace_err) == (
        sites_db.name,
        "error_sites_tracked",
        other.id,
    )

    third = await TrackedRecord(code="gamma").insert()
    with pytest.raises(pymongo.errors.DuplicateKeyError) as update_caught:
        await third.update({"$set": {"code": "alpha"}})
    update_err = update_caught.value
    assert isinstance(update_err, ExternalError)
    assert (str(update_err), update_err.beanie_hint) == (
        "duplicate key (code 11000)",
        DRIVER_HINT,
    )
    assert _place(update_err) == (
        sites_db.name,
        "error_sites_tracked",
        third.id,
    )


# ---- wrapped calls and AST coverage table -----------------------------------


WRAPPED_QUERY_CALLS: dict[str, Callable[[], Any]] = {
    "to_list": lambda: GadgetItem.find(BAD_FILTER).to_list(),
    "first_or_none": lambda: GadgetItem.find(BAD_FILTER).first_or_none(),
    "find_one": lambda: GadgetItem.find_one(BAD_FILTER),
    "count": lambda: GadgetItem.find(BAD_FILTER).count(),
    "exists": lambda: GadgetItem.find(BAD_FILTER).exists(),
    "distinct": lambda: GadgetItem.find(BAD_FILTER).distinct("code"),
    "update": lambda: GadgetItem.find(BAD_FILTER).update(
        {"$set": {"code": "next"}}
    ),
    "delete": lambda: GadgetItem.find(BAD_FILTER).delete(),
    "aggregate": lambda: GadgetItem.find(BAD_FILTER).aggregate([]).to_list(),
    "explain": lambda: GadgetItem.find(BAD_FILTER).explain(),
}


@pytest.mark.parametrize("name", sorted(WRAPPED_QUERY_CALLS))
async def test_wrapped_query_call_names_database_and_collection(
    name: str,
) -> None:
    async with init(GadgetItem) as database:
        with pytest.raises(pymongo.errors.PyMongoError) as caught:
            await WRAPPED_QUERY_CALLS[name]()
        error = caught.value
        assert isinstance(error, BeanieError)
        assert (error.database, error.collection) == (
            database.name,
            "error_sites_gadgets",
        )


def test_with_place_on_uninitialized_model_keeps_original_error() -> None:
    class UninitializedEntry(Document):
        class Settings:
            name = "error_sites_uninitialized"

    error = with_place(UsageError("driver"), model=UninitializedEntry)
    assert str(error) == "driver"
    assert (error.database, error.collection) == (None, None)


def test_with_place_does_not_hide_bug_in_collection_lookup() -> None:
    class BrokenLookupEntry(Document):
        @classmethod
        def get_pymongo_collection(cls, database: Any = None) -> Any:
            raise TypeError("lookup bug")

    with pytest.raises(TypeError, match="lookup bug"):
        with_place(UsageError("driver"), model=BrokenLookupEntry)


async def _index_names_with_ended_session() -> list[str]:
    client = GadgetItem.get_pymongo_collection().database.client
    async with client.start_session() as ended_session:
        pass
    return await GadgetItem.index_names(session=ended_session)


TABLE_CALLS: dict[str, Callable[[], Any]] = {
    "FindMany.count": lambda: GadgetItem.find(BAD_FILTER).count(),
    "FindMany.exists": lambda: GadgetItem.find(BAD_FILTER).exists(),
    "DistinctMixin.distinct": lambda: GadgetItem.find(BAD_FILTER).distinct(
        "code"
    ),
    "FindMany.explain": lambda: GadgetItem.find(BAD_FILTER).explain(),
    "AggregationQuery.explain": lambda: GadgetItem.aggregate(
        [{"$bogus": {}}]
    ).explain(),
    "Frame.explain": lambda: GadgetItem.find(BAD_FILTER).frame().explain(),
    "FindMany.paginate": lambda: GadgetItem.find(BAD_FILTER).paginate(limit=1),
    "FindOne._find_one": lambda: GadgetItem.find_one(BAD_FILTER),
    "FindModelInterface.estimated_count": lambda: GadgetItem.estimated_count(
        max_time_ms=-1
    ),
    "Document.index_names": _index_names_with_ended_session,
    "Document.index_usage": lambda: GadgetItem.index_usage(max_time_ms=-1),
    "Selection.ids": lambda: Selection(
        GadgetItem.find(BAD_FILTER), False
    ).ids(),
}

NO_CLASS = "the first argument is not a document class"
INIT_REASON = (
    f"{NO_CLASS}: an initializer, the error is raised while init_beanie runs"
)
AUTH_REASON = f"{NO_CLASS}: an object of the auth part, no model of a document"

NOT_A_DOCUMENT: dict[str, str] = {
    "FindQuery.count": "overridden by FindMany.count (the base is not called)",
    "FindQuery.exists": "overridden by FindMany.exists (the base is not called)",
    "DocumentInitializer.init_document_collection": INIT_REASON,
    "DocumentInitializer.init_indexes": INIT_REASON,
    "DocumentInitializer._ensure_time_series": INIT_REASON,
    "DocumentInitializer._sync_indexes": INIT_REASON,
    "DocumentInitializer.init_search_indexes": INIT_REASON,
    "DocumentInitializer.apply_schemas": INIT_REASON,
    "init_beanie": f"{NO_CLASS}: the database that is passed in",
    "AuthSessions._revoke_where": AUTH_REASON,
    "AuthSessions._note_provider_family": AUTH_REASON,
    "AuthSessions._deny_family": AUTH_REASON,
    "AuthSessions._deny_families": AUTH_REASON,
    "AuthSessions.refresh": AUTH_REASON,
    "AuthSessions._note_use": AUTH_REASON,
    "MFA._wrong": AUTH_REASON,
    "MFA.confirm_totp": AUTH_REASON,
    "MFA._accept_totp": AUTH_REASON,
    "MFA._accept_recovery": AUTH_REASON,
    "MFA._make_recovery_codes": AUTH_REASON,
    "MFA._use_proof": AUTH_REASON,
    "MongoKeyedCounter.prepare": AUTH_REASON,
    "MongoKeyedCounter.get_many": AUTH_REASON,
    "MongoKeyedCounter.wait": AUTH_REASON,
    "MongoKeyedCounter.increment": AUTH_REASON,
    "MongoKeyedCounter.increment_many": AUTH_REASON,
    "MongoKeyedCounter.reserve": AUTH_REASON,
    "MongoKeyedCounter.decrement": AUTH_REASON,
    "MongoKeyedCounter._delete_where": AUTH_REASON,
    "MongoKeyedCounter.reset": AUTH_REASON,
    "MongoThrottle.wait": AUTH_REASON,
    "MongoThrottle._lock_wait": AUTH_REASON,
    "MongoThrottle.attempt": AUTH_REASON,
    "MongoThrottle.failed": AUTH_REASON,
    "MongoThrottle.failed_address": AUTH_REASON,
    "MongoThrottle.succeeded": AUTH_REASON,
    "_PasskeyService.has_credentials": AUTH_REASON,
    "_PasskeyService._sync_passkey_factor": AUTH_REASON,
    "_PasskeyService._drop_passkey_factor_if_empty": AUTH_REASON,
    "_PasskeyService._store_challenge": AUTH_REASON,
    "_PasskeyService._consume_challenge": AUTH_REASON,
    "_PasskeyService.registration_complete": AUTH_REASON,
    "_PasskeyService.authentication_complete": AUTH_REASON,
    "_PasskeyService.list_credentials": AUTH_REASON,
    "_PasskeyService.remove_credential": AUTH_REASON,
}


def _is_wrap_driver_errors(decorator: ast.expr) -> bool:
    name = (
        decorator.id
        if isinstance(decorator, ast.Name)
        else getattr(decorator, "attr", None)
    )
    return name == "wrap_driver_errors"


def _decorated_calls() -> set[str]:
    found: set[str] = set()

    def walk(node: ast.AST, prefix: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                walk(child, [*prefix, child.name])
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if any(
                    _is_wrap_driver_errors(dec) for dec in child.decorator_list
                ):
                    found.add(".".join([*prefix, child.name]))
                walk(child, [*prefix, child.name])

    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        walk(ast.parse(path.read_text(encoding="utf8")), [])
    return found


def test_every_wrap_driver_errors_call_is_accounted_for() -> None:
    assert _decorated_calls() == set(TABLE_CALLS) | set(NOT_A_DOCUMENT)
    assert not (set(TABLE_CALLS) & set(NOT_A_DOCUMENT))


@pytest.mark.parametrize("name", sorted(TABLE_CALLS))
async def test_table_decorated_call_carries_place(name: str) -> None:
    async with init(GadgetItem) as database:
        with pytest.raises(pymongo.errors.PyMongoError) as caught:
            await TABLE_CALLS[name]()
        error = caught.value
        assert isinstance(error, BeanieError)
        assert (error.database, error.collection) == (
            database.name,
            "error_sites_gadgets",
        )


# ---- complete error-family place matrix -------------------------------------


async def _trigger_stored(database: Any) -> None:
    await database["error_sites_family_entries"].insert_one(
        {"quantity": "invalid"}
    )
    await FamilyEntry.find_one()


async def _trigger_snapshot_change(database: Any) -> None:
    item = await FamilyEntry(quantity=1).insert()
    item.beanie_state.saved_state["quantity"] = 5


async def _trigger_snapshot_assignment(database: Any) -> None:
    item = await FamilyEntry(quantity=1).insert()
    item.beanie_state.saved_state = {}


async def _trigger_not_found(database: Any) -> None:
    item = await FamilyEntry(quantity=1).insert()
    await database["error_sites_family_entries"].delete_many({})
    await item.refresh()


async def _trigger_file_not_attached(database: Any) -> None:
    item = await FamilyEntry(quantity=1).insert()
    await item.avatar.read()


async def _trigger_view_changed(database: Any) -> None:
    await init_on(database, FamilyEntry, _make_family_view(5))
    await init_on(database, FamilyEntry, _make_family_view(2))


async def _trigger_init_in_class(database: Any) -> None:
    class BadSettingEntry(Document):
        class Settings:
            name = "error_sites_bad_setting"
            no_such_setting = 1

    await init_on(database, BadSettingEntry)


async def _trigger_init_outside_class(database: Any) -> None:
    await init_on(database)


def _trigger_unknown_field(database: Any) -> None:
    FamilyEntry.quantity["extra"]


def _trigger_unknown_class_value(database: Any) -> None:
    parse_obj(FamilyRoot, {"_class_id": "ghost"})


async def _trigger_driver(database: Any) -> None:
    await FamilyEntry.find(BAD_FILTER).count()


FAMILIES: dict[str, tuple[Callable[[Any], Any], set[str], str, str]] = {
    "stored data": (
        _trigger_stored,
        {"database", "collection", "document_id", "field"},
        "a stored row of FamilyEntry (collection 'error_sites_family_entries', _id ObjectId('<id>')) does not fit the model: quantity (int_parsing).",
        "Fix the row in the database, or migrate the data to the model. The values are left out of this text on purpose.",
    ),
    "snapshot change": (
        _trigger_snapshot_change,
        {"database", "collection", "document_id"},
        "beanie_state.saved_state is a copy of the snapshot that Beanie keeps, and it is read-only: changing it would not change the state of the document.",
        "Use snapshot() to take the current values as the saved state or rollback() to put the saved values back. For a changeable copy use dict(...), list(...) or copy.deepcopy(...).",
    ),
    "snapshot assignment": (
        _trigger_snapshot_assignment,
        {"database", "collection", "document_id"},
        "beanie_state.saved_state cannot be assigned, the snapshot is kept by Beanie.",
        "Use snapshot() to take the current values as the saved state or rollback() to put the saved values back.",
    ),
    "document state": (
        _trigger_not_found,
        {"database", "collection", "document_id"},
        "the FamilyEntry <id> is not in the collection",
        "It was deleted, or it was never saved: insert() it again, or use save(), which inserts a missing document.",
    ),
    "file of a document": (
        _trigger_file_not_attached,
        {"database", "collection", "document_id", "field"},
        "this field has no file",
        "Call upload() first to attach a file to this field.",
    ),
    "view changed": (
        _trigger_view_changed,
        {"database", "collection"},
        "FamilyEntryView: the view 'error_sites_family_view' is not as declared (pipeline: stored [{'$match': {'quantity': {'$gt': 5}}}], declared [{'$match': {'quantity': {'$gt': 2}}}]). Start with init_beanie(..., on_view_change=ViewChange.RECREATE) to build it again, or on_view_change=ViewChange.WARN to go on with the old one.",
        "Start with on_view_change=ViewChange.RECREATE to build the view again, or WARN to go on with the old one.",
    ),
    "init in a class": (
        _trigger_init_in_class,
        {"database"},
        "BadSettingEntry.Settings has attributes Beanie does not know: 'no_such_setting'. To keep attributes of your own in Settings, call init_beanie(..., strict_settings=False).",
        "Rename or remove the attribute, or call init_beanie(..., strict_settings=False).",
    ),
    "init outside a class": (
        _trigger_init_outside_class,
        {"database"},
        "document_models must name at least one class",
        "Pass the classes the database is for: init_beanie(db, document_models=[Product, Order]).",
    ),
    "unknown field of a reference": (
        _trigger_unknown_field,
        {"field"},
        "FamilyEntry.quantity['extra']: ['extra'] cannot follow: this value is not a dict",
        "Check the spelling and the kind of each part of the path (field, dict key, list position) against the fields of the model.",
    ),
    "unknown class value": (
        _trigger_unknown_class_value,
        {"field"},
        "a row of FamilyRoot (collection 'error_sites_family_root') has the class value 'ghost' in '_class_id', and the family has no class with that value. This is a data problem: restore the class, or migrate the rows to a class value that exists.",
        "Store only the class names that the family declares, or add the class to document_models.",
    ),
    "driver": (
        _trigger_driver,
        {"database", "collection"},
        "operation failed (code 2)",
        DRIVER_HINT,
    ),
}

NO_PLACE_FAMILIES: dict[str, str] = {
    "definition and model errors outside init": (
        "raised by the class definition or the model check, with no database"
    ),
    "migration": "the message of the step names what failed; no place worth adding",
    "cache, sync, queue, external": "no document and no collection of its own",
    "introspection": "IR errors, not data errors",
}

SYNC_FAMILIES = {"unknown field of a reference", "unknown class value"}

ALL_FAMILIES = set(FAMILIES) | set(NO_PLACE_FAMILIES)


async def _run_family_trigger(
    family: str, call: Callable[[Any], Any], database: Any
) -> None:
    if family in SYNC_FAMILIES:
        call(database)
    else:
        await call(database)


@pytest.mark.parametrize("family", sorted(FAMILIES))
async def test_each_error_family_carries_its_exact_place(family: str) -> None:
    call, carried, text, hint = FAMILIES[family]
    async with init(FamilyEntry, FamilyRoot) as test_db:
        database = test_db.database
        with pytest.raises(BeanieError) as caught:
            await _run_family_trigger(family, call, database)
        error = caught.value
        assert (str(error), error.beanie_hint) == (
            text.replace("<id>", str(error.document_id)),
            hint,
        )
        present = {
            attr
            for attr in ("database", "collection", "document_id", "field")
            if getattr(error, attr) is not None
        }
        assert present == carried
        if "database" in carried:
            assert error.database == database.name


def test_error_family_tables_are_disjoint_and_documented() -> None:
    assert all(NO_PLACE_FAMILIES.values())
    assert not (set(FAMILIES) & set(NO_PLACE_FAMILIES))
    assert len(ALL_FAMILIES) == 15
