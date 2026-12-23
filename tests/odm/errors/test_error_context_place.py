"""Optional context on BeanieError: database, collection, document_id, field.

None by default; filled by driver wrappers on reads and writes, by document
state and snapshot errors, by StoredDataError / UnknownClassValueError /
UnknownFieldError, by file errors, and by view errors. Never holds a user
value.
"""

import inspect
import pickle
from collections.abc import AsyncIterator
from typing import Annotated, Any

import bson.errors
import pymongo
import pymongo.errors
import pytest
from pydantic import model_validator

from beanie import Document, View
from beanie._odm.fields.stored_file import bucket_of
from beanie._odm.utils.error_context import with_place
from beanie._odm.utils.parsing import parse_obj
from beanie.exceptions import (
    BeanieError,
    DocumentNotFoundError,
    FileMissingError,
    FileNotAttachedError,
    RevisionConflictError,
    SnapshotAssignmentError,
    SnapshotChangeError,
    StateManagementOffError,
    StoredDataError,
    UnknownClassValueError,
    UnknownFieldError,
    UsageError,
    ViewChangedError,
)
from beanie.fields import FileRule, StoredFile
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature

PLACE_NAMES = ("database", "collection", "document_id", "field")
SECRET_VALUE = "s3cr3t-context-value"

STORED_HINT = (
    "Fix the row in the database, or migrate the data to the model. "
    "The values are left out of this text on purpose."
)
FIELD_HINT = (
    "Check the spelling and the kind of each part of the path (field, dict "
    "key, list position) against the fields of the model."
)
SNAPSHOT_HINT = (
    "Use snapshot() to take the current values as the saved state or "
    "rollback() to put the saved values back. For a changeable copy use "
    "dict(...), list(...) or copy.deepcopy(...)."
)


class LedgerEntry(Document):
    code: str

    class Settings:
        name = "error_context_ledger_entries"
        use_revision = True
        indexes = []


class UniqueLedgerEntry(Document):
    code: str

    class Settings:
        name = "error_context_unique_entries"
        indexes = [pymongo.IndexModel([("code", 1)], unique=True)]


class PlainRecord(Document):
    code: str

    class Settings:
        name = "error_context_plain_records"


class ComponentPart(Document):
    code: int = 0


class InventoryItem(Document):
    quantity: int = 0
    component: ComponentPart | None = None

    class Settings:
        name = "error_context_inventory"


class VehicleFamily(Document):
    class Settings:
        name = "error_context_vehicles"
        is_root = True


class SedanVehicle(VehicleFamily):
    class Settings:
        class_value = "sedan"


class GuardedRecord(Document):
    quantity: int = 0

    @model_validator(mode="after")
    def refuse_record(self) -> "GuardedRecord":
        raise ValueError("refused")

    class Settings:
        name = "error_context_guarded"


class TrackedDocument(Document):
    tags: list[str] = []
    labels: dict[str, int] = {}

    class Settings:
        name = "error_context_tracked"
        use_state_management = True
        state_management_save_previous = True


class MetricSource(Document):
    amount: int = 0

    class Settings:
        name = "error_context_metric_source"
        use_state_management = True


class ProfileDocument(Document):
    code: str = "default"
    avatar: Annotated[StoredFile, FileRule(max_size=1000)] = StoredFile()

    class Settings:
        name = "error_context_profiles"
        indexes = [pymongo.IndexModel([("code", 1)], unique=True)]


def _make_metric_view(threshold: int) -> type[View]:
    class MetricView(View):
        amount: int

        class Settings:
            name = "error_context_metric_view"
            source = MetricSource
            pipeline = [{"$match": {"amount": {"$gt": threshold}}}]

    return MetricView


def _driver_classes() -> list[type[Exception]]:
    found: list[type[Exception]] = []
    for module in (pymongo.errors, bson.errors):
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if issubclass(cls, Exception):
                found.append(cls)
    return found


def _snapshot_text(attr: str) -> str:
    return (
        f"beanie_state.{attr} is a copy of the snapshot that Beanie keeps, "
        "and it is read-only: changing it would not change the state of the "
        "document."
    )


DICT_MUTATIONS = {
    "setitem": lambda target: target.__setitem__("key", 1),
    "delitem": lambda target: target.__delitem__("key"),
    "update": lambda target: target.update({"key": 1}),
    "pop": lambda target: target.pop("key", None),
    "popitem": lambda target: target.popitem(),
    "setdefault": lambda target: target.setdefault("key", 1),
    "clear": lambda target: target.clear(),
    "ior": lambda target: target.__ior__({"key": 1}),
}

LIST_MUTATIONS = {
    "setitem": lambda target: target.__setitem__(0, "other"),
    "delitem": lambda target: target.__delitem__(0),
    "append": lambda target: target.append("other"),
    "extend": lambda target: target.extend(["other"]),
    "insert": lambda target: target.insert(0, "other"),
    "pop": lambda target: target.pop(),
    "remove": lambda target: target.remove("first"),
    "clear": lambda target: target.clear(),
    "sort": lambda target: target.sort(),
    "reverse": lambda target: target.reverse(),
    "iadd": lambda target: target.__iadd__(["other"]),
    "imul": lambda target: target.__imul__(2),
}


def test_the_four_context_names_are_none_by_default() -> None:
    error = UsageError("invalid call")
    assert [getattr(error, name) for name in PLACE_NAMES] == [None] * 4


def test_the_constructor_takes_context_names_by_keyword() -> None:
    error = UsageError(
        "invalid call",
        database="shop",
        collection="orders",
        document_id="ord-1",
        field="total",
    )
    assert (error.database, error.collection) == ("shop", "orders")
    assert (error.document_id, error.field) == ("ord-1", "total")


def test_context_attributes_survive_pickling() -> None:
    error = UsageError("invalid call", collection="orders")
    restored = pickle.loads(pickle.dumps(error))
    assert restored.collection == "orders"


def test_no_driver_error_class_defines_the_context_attribute_names() -> None:
    clashes = [
        (cls.__name__, name)
        for cls in _driver_classes()
        for name in PLACE_NAMES
        if hasattr(cls, name) and not issubclass(cls, BeanieError)
    ]
    assert clashes == []


def test_a_compound_document_id_is_not_stored_on_the_error() -> None:
    compound = with_place(UsageError("bad"), document_id={"email": "a@b.c"})
    assert compound.document_id is None
    assert with_place(UsageError("bad"), document_id=7).document_id == 7


async def test_a_missing_document_names_database_collection_and_id() -> None:
    async with init(LedgerEntry) as database:
        entry = await LedgerEntry(code="alpha").insert()
        await entry.delete()
        entry.code = "beta"
        with pytest.raises(DocumentNotFoundError) as caught:
            await entry.replace()
        error = caught.value
        assert error.collection == "error_context_ledger_entries"
        assert error.database == database.name
        assert error.document_id == entry.id


async def test_a_revision_conflict_names_collection_and_id() -> None:
    async with init(LedgerEntry):
        first = await LedgerEntry(code="alpha").insert()
        stale = await LedgerEntry.get(first.id)
        assert stale is not None
        first.code = "beta"
        await first.save()
        stale.code = "gamma"
        with pytest.raises(RevisionConflictError) as caught:
            await stale.save()
        assert caught.value.collection == "error_context_ledger_entries"
        assert caught.value.document_id == first.id


async def test_a_driver_error_of_a_read_names_database_and_collection() -> (
    None
):
    async with init(LedgerEntry) as database:
        with pytest.raises(pymongo.errors.PyMongoError) as caught:
            await LedgerEntry.find({"$bogus": 1}).to_list()
        error = caught.value
        assert isinstance(error, BeanieError)
        assert error.collection == "error_context_ledger_entries"
        assert error.database == database.name


async def test_a_duplicate_key_of_an_insert_has_collection_and_id() -> None:
    async with init(UniqueLedgerEntry):
        await UniqueLedgerEntry(code="dup").insert()
        second = UniqueLedgerEntry(code="dup")
        with pytest.raises(pymongo.errors.DuplicateKeyError) as caught:
            await second.insert()
        error = caught.value
        assert isinstance(error, BeanieError)
        assert error.collection == "error_context_unique_entries"
        assert error.document_id == second.id


async def test_no_error_attribute_holds_a_document_value() -> None:
    async with init(LedgerEntry):
        entry = await LedgerEntry(code=SECRET_VALUE).insert()
        await entry.delete()
        entry.code = f"{SECRET_VALUE}-next"
        with pytest.raises(DocumentNotFoundError) as caught:
            await entry.replace()
        assert SECRET_VALUE not in repr(vars(caught.value))


async def test_state_management_off_error_names_collection_and_id() -> None:
    async with init(PlainRecord):
        record = await PlainRecord(code="alpha").insert()
        with pytest.raises(StateManagementOffError) as caught:
            record.beanie_state.changes()
        assert caught.value.collection == "error_context_plain_records"
        assert caught.value.document_id == record.id


async def test_stored_row_that_does_not_fit_names_collection_and_id() -> None:
    async with init(LedgerEntry) as test_db:
        await test_db.database["error_context_ledger_entries"].insert_one(
            {"_id": "row-1", "code": {SECRET_VALUE: 1}}
        )
        with pytest.raises(StoredDataError) as caught:
            await LedgerEntry.find_one({"_id": "row-1"})
        error = caught.value
        assert error.collection == "error_context_ledger_entries"
        assert error.document_id == "row-1"
        assert SECRET_VALUE not in repr(vars(error))


@pytest.fixture
async def field_context_db() -> AsyncIterator[Any]:
    async with init(
        ComponentPart,
        InventoryItem,
        VehicleFamily,
        SedanVehicle,
        GuardedRecord,
    ) as test_db:
        yield test_db.database


async def test_stored_data_error_names_the_failing_field(
    field_context_db: Any,
) -> None:
    row = await field_context_db["error_context_inventory"].insert_one(
        {"quantity": SECRET_VALUE}
    )
    with pytest.raises(StoredDataError) as caught:
        await InventoryItem.find_one()
    error = caught.value
    assert error.field == "quantity"
    assert (error.database, error.collection, error.document_id) == (
        field_context_db.name,
        "error_context_inventory",
        row.inserted_id,
    )
    assert str(error) == (
        "a stored row of InventoryItem (collection 'error_context_inventory', "
        f"_id {row.inserted_id!r}) does not fit the model: quantity "
        "(int_parsing)."
    )
    assert error.beanie_hint == STORED_HINT
    assert SECRET_VALUE not in str(error)
    assert SECRET_VALUE not in repr(error.__dict__)


async def test_stored_data_error_field_is_the_nested_failing_path(
    field_context_db: Any,
) -> None:
    row = await field_context_db["error_context_inventory"].insert_one(
        {"quantity": 1, "component": {"code": SECRET_VALUE}}
    )
    with pytest.raises(StoredDataError) as caught:
        await InventoryItem.find_one()
    error = caught.value
    assert error.field == "component.code"
    assert (error.database, error.collection, error.document_id) == (
        field_context_db.name,
        "error_context_inventory",
        row.inserted_id,
    )
    assert str(error) == (
        "a stored row of InventoryItem (collection 'error_context_inventory', "
        f"_id {row.inserted_id!r}) does not fit the model: component.code "
        "(int_parsing)."
    )
    assert error.beanie_hint == STORED_HINT
    assert SECRET_VALUE not in str(error)


def test_unknown_class_value_names_the_class_key(
    field_context_db: Any,
) -> None:
    with pytest.raises(UnknownClassValueError) as caught:
        parse_obj(VehicleFamily, {"_class_id": SECRET_VALUE})
    assert caught.value.field == "_class_id"
    assert str(caught.value) == (
        "a row of VehicleFamily (collection 'error_context_vehicles') has "
        f"the class value {SECRET_VALUE!r} in '_class_id', and the family has "
        "no class with that value. This is a data problem: restore the class, "
        "or migrate the rows to a class value that exists."
    )
    assert caught.value.beanie_hint == (
        "Store only the class names that the family declares, or add the "
        "class to document_models."
    )


def test_list_class_value_names_the_class_key(field_context_db: Any) -> None:
    with pytest.raises(UnknownClassValueError) as caught:
        parse_obj(VehicleFamily, {"_class_id": [SECRET_VALUE]})
    assert caught.value.field == "_class_id"
    assert str(caught.value) == (
        "a row of VehicleFamily (collection 'error_context_vehicles') has "
        f"the class value {[SECRET_VALUE]!r} in '_class_id', and the family "
        "has no class with that value. This is a data problem: restore the "
        "class, or migrate the rows to a class value that exists."
    )
    assert caught.value.beanie_hint == (
        "The class value of the row must be one class name (a string), not a "
        "list or a dict: fix or migrate the row."
    )


def test_unknown_field_subscript_names_the_path(
    field_context_db: Any,
) -> None:
    with pytest.raises(UnknownFieldError) as caught:
        InventoryItem.quantity["extra"]
    assert caught.value.field == "InventoryItem.quantity['extra']"
    assert str(caught.value) == (
        "InventoryItem.quantity['extra']: ['extra'] cannot follow: this value "
        "is not a dict"
    )
    assert caught.value.beanie_hint == FIELD_HINT


def test_unknown_nested_field_names_the_whole_path(
    field_context_db: Any,
) -> None:
    with pytest.raises(UnknownFieldError) as caught:
        InventoryItem.component.nope
    assert caught.value.field == "InventoryItem.component.nope"
    assert str(caught.value) == (
        "InventoryItem.component.nope: no field 'nope' in ComponentPart, "
        "did you mean 'code'?"
    )
    assert caught.value.beanie_hint == FIELD_HINT


async def test_stored_row_refused_as_a_whole_has_no_field(
    field_context_db: Any,
) -> None:
    row = await field_context_db["error_context_guarded"].insert_one(
        {"quantity": 1}
    )
    with pytest.raises(StoredDataError) as caught:
        await GuardedRecord.find_one()
    error = caught.value
    assert error.field is None
    assert error.document_id == row.inserted_id
    assert str(error) == (
        "a stored row of GuardedRecord (collection 'error_context_guarded', "
        f"_id {row.inserted_id!r}) does not fit the model: the row "
        "(value_error)."
    )


async def test_stored_data_error_field_is_the_first_of_several_failing_fields(
    field_context_db: Any,
) -> None:
    row = await field_context_db["error_context_inventory"].insert_one(
        {"quantity": SECRET_VALUE, "component": {"code": SECRET_VALUE}}
    )
    with pytest.raises(StoredDataError) as caught:
        await InventoryItem.find_one()
    error = caught.value
    assert error.field == "quantity"
    assert str(error) == (
        "a stored row of InventoryItem (collection 'error_context_inventory', "
        f"_id {row.inserted_id!r}) does not fit the model: quantity "
        "(int_parsing), component.code (int_parsing)."
    )


@pytest.fixture
async def tracked_setup() -> AsyncIterator[tuple[TrackedDocument, Any]]:
    async with init(TrackedDocument) as database:
        document = await TrackedDocument(
            tags=["first", "second"], labels={"count": 1}
        ).insert()
        document.tags.append("third")
        await document.save_changes()
        yield document, database


def _assert_snapshot_place(
    error: SnapshotChangeError,
    document: TrackedDocument,
    database: Any,
    attr: str,
) -> None:
    assert str(error) == _snapshot_text(attr)
    assert error.beanie_hint == SNAPSHOT_HINT
    assert error.database == database.name
    assert error.collection == "error_context_tracked"
    assert error.document_id == document.id
    assert error.field is None


@pytest.mark.parametrize("attr", ["saved_state", "previous_saved_state"])
@pytest.mark.parametrize("action", sorted(DICT_MUTATIONS))
def test_every_change_of_a_snapshot_dict_carries_the_place(
    tracked_setup: tuple[TrackedDocument, Any], attr: str, action: str
) -> None:
    document, database = tracked_setup
    target = getattr(document.beanie_state, attr)
    with pytest.raises(SnapshotChangeError) as caught:
        DICT_MUTATIONS[action](target)
    _assert_snapshot_place(caught.value, document, database, attr)


@pytest.mark.parametrize("attr", ["saved_state", "previous_saved_state"])
@pytest.mark.parametrize("action", sorted(LIST_MUTATIONS))
def test_every_change_of_a_snapshot_list_carries_the_place(
    tracked_setup: tuple[TrackedDocument, Any], attr: str, action: str
) -> None:
    document, database = tracked_setup
    target = getattr(document.beanie_state, attr)["tags"]
    with pytest.raises(SnapshotChangeError) as caught:
        LIST_MUTATIONS[action](target)
    _assert_snapshot_place(caught.value, document, database, attr)


def test_change_of_nested_dict_in_snapshot_carries_the_place(
    tracked_setup: tuple[TrackedDocument, Any],
) -> None:
    document, database = tracked_setup
    with pytest.raises(SnapshotChangeError) as caught:
        document.beanie_state.saved_state["labels"]["extra"] = 1
    _assert_snapshot_place(caught.value, document, database, "saved_state")


async def test_snapshot_copy_of_an_unbound_state_has_no_place() -> None:
    async with init(TrackedDocument):
        document = await TrackedDocument(tags=["first"]).insert()
        state = pickle.loads(pickle.dumps(document.beanie_state))
        with pytest.raises(SnapshotChangeError) as caught:
            state.saved_state["tags"].append("other")
        error = caught.value
        assert str(error) == _snapshot_text("saved_state")
        assert error.beanie_hint == SNAPSHOT_HINT
        assert (error.database, error.collection, error.document_id) == (
            None,
            None,
            None,
        )


async def test_a_changed_view_names_database_collection_and_keeps_hint() -> (
    None
):
    async with scratch_database("ctx_view") as database:
        await init_on(database, MetricSource, _make_metric_view(5))
        with pytest.raises(ViewChangedError) as caught:
            await init_on(database, MetricSource, _make_metric_view(2))
        error = caught.value
        assert error.collection == "error_context_metric_view"
        assert error.database == database.name
        assert "on_view_change" in str(error)
        assert error.beanie_hint is not None
        assert "ViewChange.RECREATE" in error.beanie_hint


async def test_a_plain_collection_colliding_with_a_view_names_the_view() -> (
    None
):
    async with scratch_database("ctx_plain_view") as database:
        await init_on(database, MetricSource)
        await database["error_context_metric_view"].insert_one({"amount": 1})
        with pytest.raises(ViewChangedError) as caught:
            await init_on(database, MetricSource, _make_metric_view(5))
        error = caught.value
        assert error.collection == "error_context_metric_view"
        assert error.database == database.name
        assert "error_context_metric_view" in str(error)
        assert error.beanie_hint is not None
        assert "Beanie never drops a plain collection" in error.beanie_hint


async def test_snapshot_assignment_names_collection_and_id() -> None:
    async with init(MetricSource):
        item = await MetricSource(amount=1).insert()
        with pytest.raises(SnapshotAssignmentError) as caught:
            item.beanie_state.saved_state = {}
        assert caught.value.collection == "error_context_metric_source"
        assert caught.value.document_id == item.id


async def test_snapshot_assignment_of_an_unbound_state_has_no_place() -> None:
    async with init(MetricSource):
        item = await MetricSource(amount=1).insert()
        state = pickle.loads(pickle.dumps(item.beanie_state))
        with pytest.raises(SnapshotAssignmentError) as caught:
            state.previous_saved_state = {}
        assert caught.value.collection is None
        assert caught.value.document_id is None
        assert "previous_saved_state" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "snapshot()" in caught.value.beanie_hint


async def test_unattached_file_error_names_collection_id_and_field() -> None:
    async with init(ProfileDocument):
        profile = await ProfileDocument(code="alpha").insert()
        with pytest.raises(FileNotAttachedError) as caught:
            await profile.avatar.read()
        assert caught.value.collection == "error_context_profiles"
        assert caught.value.document_id == profile.id
        assert caught.value.field == "avatar"


async def test_missing_gridfs_file_names_collection_id_and_field() -> None:
    async with init(ProfileDocument):
        profile = await ProfileDocument(code="alpha").insert()
        await profile.avatar.upload(b"data", filename="avatar.txt")
        await profile.save()
        await bucket_of(profile).delete(profile.avatar.id)
        with pytest.raises(FileMissingError) as caught:
            await profile.avatar.read()
        assert caught.value.collection == "error_context_profiles"
        assert caught.value.document_id == profile.id
        assert caught.value.field == "avatar"
        assert "was it removed" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "Upload the file again" in caught.value.beanie_hint


async def test_duplicate_key_on_replace_and_save_carries_id() -> None:
    async with init(ProfileDocument):
        await ProfileDocument(code="alpha").insert()
        second = await ProfileDocument(code="beta").insert()
        second.code = "alpha"
        with pytest.raises(pymongo.errors.DuplicateKeyError) as replace_err:
            await second.replace()
        assert isinstance(replace_err.value, BeanieError)
        assert replace_err.value.document_id == second.id
        assert replace_err.value.collection == "error_context_profiles"

        with pytest.raises(pymongo.errors.DuplicateKeyError) as save_err:
            await second.save()
        assert isinstance(save_err.value, BeanieError)
        assert save_err.value.document_id == second.id


async def test_refused_replace_carries_collection_and_id() -> None:
    async with init(MetricSource) as test_db:
        item = await MetricSource(amount=1).insert()
        await test_db.database.command(
            "collMod",
            "error_context_metric_source",
            validator={"amount": {"$lt": 10}},
            validationLevel="strict",
            validationAction="error",
        )
        item.amount = 50
        with pytest.raises(pymongo.errors.WriteError) as caught:
            await item.replace()
        assert isinstance(caught.value, BeanieError)
        assert caught.value.collection == "error_context_metric_source"
        assert caught.value.document_id == item.id
