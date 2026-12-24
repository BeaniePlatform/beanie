"""End-to-end public-API scenario for handling Beanie ODM errors.

Exercises the documented exception hierarchy, hints, codes, and place context
(database, collection, document_id, field) strictly through public Beanie APIs.
"""

from typing import Annotated

import pytest
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.database import Database
from beanie.exceptions import (
    BeanieError,
    CollectionNotInitializedError,
    DatabaseMismatchError,
    DocumentNotFoundError,
    ExternalError,
    MissingIdError,
    ModelError,
    NotSupportedError,
    QueryError,
    RevisionConflictError,
    StateManagementOffError,
    StateNotSavedError,
    StoredDataError,
    UpdateError,
    UsageError,
)
from beanie.fields import Indexed
from beanie.operators import Nor, Not
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.scenario


class WarehouseItem(Document):
    sku: Annotated[str, Indexed(unique=True)]
    quantity: int = 0

    class Settings:
        name = "scenario_errors_warehouse_items"
        use_revision = True
        use_state_management = True


class PlainMemo(Document):
    title: str

    class Settings:
        name = "scenario_errors_plain_memos"


class UninitializedCatalog(Document):
    title: str


async def test_application_handles_odm_errors_through_public_api() -> None:
    # 1. Calling into an uninitialized model gives CollectionNotInitializedError
    with pytest.raises(CollectionNotInitializedError) as uninit_err:
        UninitializedCatalog.get_pymongo_collection()
    assert isinstance(uninit_err.value, BeanieError)
    assert "UninitializedCatalog" in str(uninit_err.value)
    assert uninit_err.value.beanie_hint is not None
    assert "init_beanie" in uninit_err.value.beanie_hint

    # 2. Invalid model Settings during init raises ModelError naming the database
    class MisconfiguredItem(Document):
        title: str

        class Settings:
            unknown_flag = True

    async with scratch_database("scen_bad_init") as bad_db:
        with pytest.raises(ModelError) as model_err:
            await init_on(bad_db, MisconfiguredItem)
        assert model_err.value.database == bad_db.name
        assert "unknown_flag" in str(model_err.value)
        assert model_err.value.beanie_hint == (
            "Rename or remove the attribute, or call "
            "init_beanie(..., strict_settings=False)."
        )

    # 3. Operator and query construction errors inherit BeanieError
    with pytest.raises(QueryError) as not_err:
        _ = Not(True).query
    assert isinstance(not_err.value, BeanieError)
    assert "Not() needs a query expression" in str(not_err.value)
    assert not_err.value.beanie_hint is not None
    assert "Pass a model field comparison" in not_err.value.beanie_hint

    with pytest.raises(QueryError) as nor_err:
        _ = Nor().query
    assert "Nor() needs at least one query expression" in str(nor_err.value)
    assert nor_err.value.beanie_hint == (
        "Pass the conditions as arguments; do not call it with an empty list "
        "or no arguments."
    )

    # 4. Full CRUD, state, revision, bulk, multi-db, stored-data, and driver errors
    async with init(WarehouseItem, PlainMemo) as database:
        # MissingIdError on unsaved replace, StateNotSavedError on unsaved save_changes
        with pytest.raises(MissingIdError) as missing_id_err:
            await PlainMemo(title="unsaved").replace()
        assert missing_id_err.value.collection == "scenario_errors_plain_memos"
        assert str(missing_id_err.value) == "Document must have an id"
        assert missing_id_err.value.beanie_hint is not None
        assert "insert()" in missing_id_err.value.beanie_hint

        with pytest.raises(StateNotSavedError) as not_saved_err:
            await WarehouseItem(sku="SKU-NEW").save_changes()
        assert (
            not_saved_err.value.collection == "scenario_errors_warehouse_items"
        )
        assert str(not_saved_err.value) == "No state was saved"
        assert not_saved_err.value.beanie_hint is not None
        assert "save it first" in not_saved_err.value.beanie_hint

        # StateManagementOffError on a document without state management
        memo = await PlainMemo(title="saved").insert()
        with pytest.raises(StateManagementOffError) as state_off_err:
            await memo.save_changes()
        assert state_off_err.value.document_id == memo.id
        assert (
            str(state_off_err.value)
            == "State management is turned off for this document"
        )
        assert (
            state_off_err.value.beanie_hint
            == "Set use_state_management = True in the Settings of the class."
        )

        # UsageError and UpdateError on bad write arguments
        item = await WarehouseItem(sku="SKU-1", quantity=10).insert()
        with pytest.raises(UsageError) as usage_err:
            await item.update({"$set": {"quantity": 11}}, on_conflict="RAISE")
        assert "on_conflict" in str(usage_err.value)
        assert usage_err.value.beanie_hint is not None
        assert "on_conflict" in usage_err.value.beanie_hint

        with pytest.raises(UpdateError) as update_err:
            await item.update({"$set": 5})
        assert "'$set'" in str(update_err.value)
        assert update_err.value.beanie_hint is not None
        assert "mapping" in update_err.value.beanie_hint

        # ExternalError + DuplicateKeyError on unique index violation
        duplicate = WarehouseItem(sku="SKU-1", quantity=1)
        with pytest.raises(ExternalError) as dup_err:
            await duplicate.insert()
        assert isinstance(dup_err.value, DuplicateKeyError)
        assert str(dup_err.value) == "duplicate key (code 11000)"
        assert dup_err.value.beanie_hint == (
            "The database or the driver refused the call. "
            "The error of the driver is in __cause__."
        )
        assert dup_err.value.database == database.name
        assert dup_err.value.collection == "scenario_errors_warehouse_items"
        assert dup_err.value.document_id == duplicate.id

        # RevisionConflictError on stale concurrent write
        stale = await WarehouseItem.get(item.id)
        assert stale is not None
        await item.update({"$set": {"quantity": 20}})
        with pytest.raises(RevisionConflictError) as rev_err:
            await stale.replace()
        assert rev_err.value.document_id == item.id
        assert "revision" in str(rev_err.value).lower()
        assert rev_err.value.beanie_hint is not None
        assert "ignore_revision" in rev_err.value.beanie_hint

        # NotSupportedError on unsupported BulkWriter option
        async with BulkWriter() as writer:
            with pytest.raises(NotSupportedError) as unsupported_err:
                await WarehouseItem.insert_many(
                    [WarehouseItem(sku="SKU-2")],
                    bulk_writer=writer,
                    ordered=False,
                )
            assert "pymongo_kwargs" in str(unsupported_err.value)
            assert unsupported_err.value.beanie_hint is not None
            assert "BulkWriter" in unsupported_err.value.beanie_hint

        # DatabaseMismatchError when switching to an unprepared database
        async with (
            scratch_database("scen_other") as other_db,
            Database(other_db),
        ):
            with pytest.raises(DatabaseMismatchError) as mismatch_err:
                await WarehouseItem.find_all().to_list()
            assert "WarehouseItem" in str(mismatch_err.value)
            assert mismatch_err.value.beanie_hint is not None
            assert "add_database" in mismatch_err.value.beanie_hint

        # DocumentNotFoundError when updating a deleted row
        await WarehouseItem.find_all().delete()
        with pytest.raises(DocumentNotFoundError) as not_found_err:
            await item.update({"$set": {"quantity": 30}})
        assert not_found_err.value.document_id == item.id
        assert "WarehouseItem" in str(not_found_err.value)
        assert not_found_err.value.beanie_hint is not None
        assert "insert()" in not_found_err.value.beanie_hint

        # StoredDataError when reading a corrupt row from the collection
        inserted = await database.database[
            "scenario_errors_warehouse_items"
        ].insert_one({"sku": "SKU-CORRUPT", "quantity": "not-an-int"})
        with pytest.raises(StoredDataError) as stored_err:
            await WarehouseItem.find_one({"_id": inserted.inserted_id})
        assert stored_err.value.database == database.name
        assert stored_err.value.collection == "scenario_errors_warehouse_items"
        assert stored_err.value.document_id == inserted.inserted_id
        assert stored_err.value.field == "quantity"
        assert "quantity (int_parsing)" in str(stored_err.value)
        assert stored_err.value.beanie_hint == (
            "Fix the row in the database, or migrate the data to the model. "
            "The values are left out of this text on purpose."
        )
        assert "not-an-int" not in str(stored_err.value)
