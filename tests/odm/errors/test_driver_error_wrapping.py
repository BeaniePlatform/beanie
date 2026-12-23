"""Feature tests for real-MongoDB driver error wrapping: short fixed text,
original driver error in __cause__, no value leakage, failpoint faults, and
65-bit integer OverflowDriverError."""

import asyncio
import logging
import pickle
from collections.abc import Mapping
from typing import Any

import pytest
from pymongo import AsyncMongoClient, IndexModel
from pymongo.errors import (
    BulkWriteError,
    ClientBulkWriteException,
    DuplicateKeyError,
    InvalidOperation,
    NetworkTimeout,
    OperationFailure,
    PyMongoError,
    ServerSelectionTimeoutError,
    WriteError,
)

from beanie import Document
from beanie._modes import Mode
from beanie._odm.bulk import BulkWriter
from beanie._odm.operators.update.general import Set
from beanie._odm.utils import driver_errors
from beanie._odm.utils.driver_errors import (
    _WRAPPERS,
    refused,
    reraise,
    wrap,
    wrap_driver_errors,
    wrapped_class,
)
from beanie._odm.utils.error_text import with_hint
from beanie.exceptions import BeanieError, ExternalError
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Tool, Toolbox
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.feature

SECRET = "ann.secret@example.com"
OVERFLOW_VALUE = 2**70 + 12345


# --- local domain models ----------------------------------------------------


class MemberAccount(Document):
    email: str

    class Settings:
        indexes = [IndexModel([("email", 1)], unique=True)]


class InventoryItem(Document):
    name: str

    class Settings:
        indexes = [IndexModel([("name", 1)], unique=True)]


class BrokenIndexItem(Document):
    name: str

    class Settings:
        indexes = [
            IndexModel([("name", 1)], partialFilterExpression={"$bogus": 1})
        ]


class CachedCounter(Document):
    total: int = 1

    class Settings:
        use_cache = True


# --- helpers ----------------------------------------------------------------


def _assert_wrapped(caught: Any, driver_class: type[Exception]) -> None:
    error = caught.value
    assert isinstance(error, driver_class)
    assert isinstance(error, ExternalError)
    assert isinstance(error, BeanieError)
    assert isinstance(error.__cause__, driver_class)
    assert not isinstance(error.__cause__, ExternalError)


def _driver_error_with_secret(driver_class: type[Exception]) -> Exception:
    if driver_class is BulkWriteError:
        return BulkWriteError({"writeErrors": [{"errmsg": SECRET}]})
    if driver_class is ClientBulkWriteException:
        return ClientBulkWriteException(
            {"writeErrors": [{"errmsg": SECRET}]}, False
        )
    return driver_class(SECRET)


def _fields_without_details(error: Exception) -> dict[str, Any]:
    return {
        name: value
        for name, value in vars(error).items()
        if "details" not in name and "cause" not in name
    }


def _mcp_toolbox(database: Any, errors: Mapping[str, Exception]) -> Toolbox:
    class ErrorToolbox(Toolbox):
        def tools(self) -> list[Tool]:
            def make(name: str, error: Exception) -> Tool:
                async def handler(arguments: Any) -> Any:
                    await asyncio.sleep(0)
                    raise error

                return Tool(name, "d", {"type": "object"}, handler)

            return [
                *super().tools(),
                *(make(name, error) for name, error in errors.items()),
            ]

    return ErrorToolbox(
        DataService(
            database,
            Policy(mode=Mode.FULL),
            models={"MemberAccount": MemberAccount},
        )
    )


# --- short text, __cause__, and no value leakage ----------------------------


async def test_duplicate_key_keeps_driver_fields_and_cause_without_leaking_value():
    async with init(MemberAccount):
        await MemberAccount(email=SECRET).insert()
        with pytest.raises(ExternalError) as caught:
            await MemberAccount(email=SECRET).insert()
    error = caught.value
    assert isinstance(error, DuplicateKeyError)
    assert isinstance(error.__cause__, DuplicateKeyError)
    assert SECRET in str(error.__cause__)
    assert error.code == 11000
    assert error.beanie_code == "duplicate_key"
    assert error.details is not None
    assert error.details["keyValue"] == {"email": SECRET}

    assert str(error) == "duplicate key (code 11000)"
    assert error.message == "duplicate key (code 11000)"
    assert SECRET not in str(error)
    assert SECRET not in repr(error)
    assert SECRET not in str(error.args)
    assert SECRET not in with_hint(error)
    assert SECRET not in str(_fields_without_details(error))


@pytest.mark.parametrize(
    "driver_class",
    sorted(_WRAPPERS, key=lambda cls: cls.__name__),
    ids=lambda cls: cls.__name__,
)
def test_no_wrapped_class_leaks_driver_text_or_keeps_it_in_private_fields(
    driver_class,
):
    wrapped = wrap(_driver_error_with_secret(driver_class))
    assert SECRET not in str(wrapped)
    assert SECRET not in repr(wrapped)
    assert str(wrapped).startswith(wrapped.beanie_code.replace("_", " "))
    assert SECRET not in str(_fields_without_details(wrapped))

    again = pickle.loads(pickle.dumps(wrapped))
    assert SECRET not in str(_fields_without_details(again))
    assert SECRET not in str(again)


def test_short_text_includes_server_code_only_when_present():
    with_code = wrap(OperationFailure(SECRET, 13))
    assert str(with_code) == "operation failed (code 13)"
    without_code = wrap(OperationFailure(SECRET))
    assert str(without_code) == "operation failed"


def test_refused_error_hides_driver_text_from_private_fields():
    original = OperationFailure(SECRET, 13)
    made = refused(original, "the database refused", hint="h", code="c")
    assert SECRET not in str(_fields_without_details(made))


def test_wrap_reraise_and_decorator_preserve_semantics():
    original = DuplicateKeyError(
        f"E11000 duplicate key {SECRET}", 11000, {"k": SECRET}
    )
    wrapped = wrap(original)
    for cls in (
        DuplicateKeyError,
        OperationFailure,
        PyMongoError,
        ExternalError,
        BeanieError,
        Exception,
    ):
        assert isinstance(wrapped, cls)
    assert type(wrapped) is not DuplicateKeyError
    assert type(wrapped).__name__ == "DuplicateKeyDriverError"
    assert str(wrapped) == "duplicate key (code 11000)"
    assert wrapped.args == ("duplicate key (code 11000)",)
    assert wrapped.code == 11000
    assert wrapped.details == {"k": SECRET}

    assert wrapped_class(DuplicateKeyError) is wrapped_class(DuplicateKeyError)
    assert wrapped_class(NetworkTimeout) is not wrapped_class(
        DuplicateKeyError
    )

    with pytest.raises(ExternalError) as caught:
        reraise(original)
    assert caught.value.__cause__ is original
    assert str(caught.value) == "duplicate key (code 11000)"
    assert "E11000" not in str(caught.value)
    assert SECRET not in str(caught.value)

    with pytest.raises(ExternalError) as already_wrapped:
        reraise(wrapped)
    assert already_wrapped.value is wrapped
    assert already_wrapped.value.__cause__ is None


def test_unknown_write_error_subclass_uses_nearest_wrapper_without_creating_class():
    class CustomWriteError(WriteError):
        pass

    before = len(ExternalError.__subclasses__())
    wrapped = wrap(CustomWriteError("custom", 11000, {"k": 1}))
    assert type(wrapped) is wrapped_class(WriteError)
    assert str(wrapped) == "write failed (code 11000)"
    assert wrapped.code == 11000
    assert len(ExternalError.__subclasses__()) == before


async def test_wrap_driver_errors_decorator_wraps_only_driver_errors():
    @wrap_driver_errors
    async def refuse() -> None:
        await asyncio.sleep(0)
        raise OperationFailure("refused", 13)

    @wrap_driver_errors
    async def mistake() -> None:
        await asyncio.sleep(0)
        raise KeyError("not a driver error")

    with pytest.raises(ExternalError) as caught:
        await refuse()
    _assert_wrapped(caught, OperationFailure)
    assert str(caught.value) == "operation failed (code 13)"
    assert caught.value.beanie_code == "operation_failed"
    with pytest.raises(KeyError):
        await mistake()


# --- access, audit, and MCP see no secret value -----------------------------


async def test_access_service_audit_and_mcp_never_expose_duplicate_value(
    caplog,
):
    async with init(MemberAccount) as env:
        database = env.database

        async def insert_twice() -> None:
            await MemberAccount(email=SECRET).insert()
            await MemberAccount(email=SECRET).insert()

        audit = MemoryAudit()
        service = DataService(
            database,
            Policy(mode=Mode.FULL),
            audit=audit,
            models={"MemberAccount": MemberAccount},
        )
        collection_name = MemberAccount.get_pymongo_collection().name

        with (
            caplog.at_level(logging.WARNING, logger="beanie.platform.access"),
            pytest.raises(ExternalError) as caught,
        ):
            await service._audited("insert", collection_name, {}, insert_twice)

        service_error = caught.value
        assert SECRET not in caplog.text
        assert "beanie.platform.access" in caplog.text
        assert SECRET not in str(service_error)
        assert SECRET not in repr(service_error)
        assert service_error.beanie_code == "database_failed"

        audit_error = audit.events[-1].error or ""
        assert SECRET not in audit_error
        assert "code 11000" in audit_error

        # Nested _audited keeps short text in both inner and outer audit events
        nested_audit = MemoryAudit()
        nested_service = DataService(
            database,
            Policy(mode=Mode.FULL),
            audit=nested_audit,
            models={"MemberAccount": MemberAccount},
        )

        async def outer() -> None:
            await nested_service._audited(
                "insert",
                collection_name,
                {},
                lambda: MemberAccount(email=SECRET).insert(),
            )

        with pytest.raises(ExternalError):
            await nested_service._audited("batch", None, {}, outer)
        inner_event, outer_event = (
            nested_audit.events[-2],
            nested_audit.events[-1],
        )
        assert SECRET not in (inner_event.error or "")
        assert (inner_event.error or "").startswith(
            "the database refused the request"
        )
        assert (outer_event.error or "").startswith(
            "the database refused the request"
        )
        assert SECRET not in (outer_event.error or "")

        # MCP toolbox answer hides value and details
        with pytest.raises(ExternalError) as wrapped_dup:
            await MemberAccount(email=SECRET).insert()
        box = _mcp_toolbox(database, {"dup": wrapped_dup.value})
        answer = await box.call("dup", {})
        assert answer["ok"] is False
        assert SECRET not in str(answer)
        assert "keyValue" not in str(answer)
        assert "DuplicateKeyDriverError" in answer["error"]


# --- real MongoDB ODM write/read/index paths --------------------------------


async def test_odm_writes_and_bulk_operations_wrap_driver_errors():
    async with init(InventoryItem):
        await InventoryItem(name="alpha").insert()

        # insert duplicate
        with pytest.raises(DuplicateKeyError) as caught:
            await InventoryItem(name="alpha").insert()
        _assert_wrapped(caught, DuplicateKeyError)
        assert caught.value.code == 11000
        assert type(caught.value.__cause__) is DuplicateKeyError
        assert '"alpha"' not in str(caught.value)
        assert "dup key" not in str(caught.value)

        # save duplicate (wraps once)
        other = await InventoryItem(name="beta").insert()
        other.name = "alpha"
        with pytest.raises(DuplicateKeyError) as caught:
            await other.save()
        _assert_wrapped(caught, DuplicateKeyError)
        assert type(caught.value.__cause__) is DuplicateKeyError

        # set duplicate
        other.name = "beta"
        with pytest.raises(DuplicateKeyError) as caught:
            await other.set({"name": "alpha"})
        _assert_wrapped(caught, DuplicateKeyError)

        # replace duplicate
        other.name = "alpha"
        with pytest.raises(DuplicateKeyError) as caught:
            await other.replace()
        _assert_wrapped(caught, DuplicateKeyError)
        assert type(caught.value.__cause__) is DuplicateKeyError

        # find_one().update duplicate
        with pytest.raises(DuplicateKeyError) as caught:
            await InventoryItem.find_one(InventoryItem.id == other.id).update(
                {"$set": {"name": "alpha"}}
            )
        _assert_wrapped(caught, DuplicateKeyError)

        # upsert duplicate
        with pytest.raises(DuplicateKeyError) as caught:
            await InventoryItem(name="alpha").update(
                {"$set": {"name": "alpha"}}, upsert=True
            )
        _assert_wrapped(caught, DuplicateKeyError)

        # delete with ended session -> InvalidOperation
        client = InventoryItem.get_pymongo_collection().database.client
        async with client.start_session() as session:
            pass
        with pytest.raises(InvalidOperation) as caught:
            await other.delete(session=session)
        _assert_wrapped(caught, InvalidOperation)

        # insert_many duplicate -> BulkWriteError
        with pytest.raises(BulkWriteError) as caught:
            await InventoryItem.insert_many(
                [InventoryItem(name="gamma"), InventoryItem(name="alpha")]
            )
        _assert_wrapped(caught, BulkWriteError)
        assert isinstance(caught.value, OperationFailure)

        # BulkWriter duplicate -> BulkWriteError
        with pytest.raises(BulkWriteError) as caught:
            async with BulkWriter() as bulk:
                await InventoryItem.insert_one(
                    InventoryItem(name="alpha"), bulk_writer=bulk
                )
        _assert_wrapped(caught, BulkWriteError)


async def test_odm_reads_and_query_mutations_wrap_operation_failures():
    async with init(InventoryItem):
        await InventoryItem(name="alpha").insert()
        bad = {"name": {"$bogus": 1}}

        with pytest.raises(OperationFailure) as caught:
            await InventoryItem.find(bad).delete()
        _assert_wrapped(caught, OperationFailure)

        with pytest.raises(OperationFailure) as caught:
            await InventoryItem.find(bad).update({"$set": {"x": 1}})
        _assert_wrapped(caught, OperationFailure)

        reads = {
            "to_list": lambda: InventoryItem.find(bad).to_list(),
            "first_or_none": lambda: InventoryItem.find(bad).first_or_none(),
            "count": lambda: InventoryItem.find(bad).count(),
            "exists": lambda: InventoryItem.find(bad).exists(),
            "find_one": lambda: InventoryItem.find_one(bad),
            "find_one count": lambda: InventoryItem.find_one(bad).count(),
            "aggregate": lambda: InventoryItem.aggregate(
                [{"$bogus": {}}]
            ).to_list(),
            "distinct": lambda: InventoryItem.distinct("name", bad),
            "paginate": lambda: InventoryItem.find(bad).paginate(limit=1),
        }
        for label, read in reads.items():
            with pytest.raises(OperationFailure) as caught:
                await read()
            assert isinstance(caught.value, ExternalError), label

        with pytest.raises(OperationFailure) as caught:
            async for _ in InventoryItem.find(bad):
                pass
        _assert_wrapped(caught, OperationFailure)

        assert await InventoryItem.find_one({"name": "nobody"}) is None
        assert await InventoryItem.find({"name": "nobody"}).to_list() == []


async def test_index_creation_wraps_operation_failure():
    async with scratch_database("bad_index") as database:
        with pytest.raises(OperationFailure) as caught:
            await init_on(database, BrokenIndexItem)
    _assert_wrapped(caught, OperationFailure)


# --- real server faults: failpoints and unreachable server ------------------


async def test_server_selection_timeout_and_failpoint_faults_are_wrapped():
    # Real ServerSelectionTimeoutError via closed local port
    dead_name = unique_database_name("timeout")
    dead_client: AsyncMongoClient = AsyncMongoClient(
        closed_dsn(dead_name, timeout_ms=200)
    )
    try:
        await init_on(dead_client[dead_name], InventoryItem, fast_start=True)
        with pytest.raises(ServerSelectionTimeoutError) as caught:
            await InventoryItem.find_one({"name": "alpha"})
        _assert_wrapped(caught, ServerSelectionTimeoutError)
    finally:
        await dead_client.close()

    # Real WriteError and NetworkTimeout via MongoDB configureFailPoint
    app_name = unique_app_name()
    db_name = unique_database_name("fp")
    client: AsyncMongoClient = AsyncMongoClient(
        server_dsn(),
        appName=app_name,
        socketTimeoutMS=300,
        retryReads=False,
    )
    try:
        await init_on(client[db_name], InventoryItem)
        await InventoryItem(name="alpha").insert()

        async with failpoint(
            client,
            mode={"times": 1},
            data={
                "failCommands": ["insert"],
                "writeConcernError": {
                    "code": 100,
                    "errmsg": f"secret-fault-{SECRET}",
                },
            },
        ):
            with pytest.raises(OperationFailure) as caught:
                await InventoryItem(name="beta").insert()
            _assert_wrapped(caught, OperationFailure)
            assert SECRET not in str(caught.value)

        async with failpoint(
            client,
            mode={"times": 1},
            data={
                "failCommands": ["aggregate"],
                "blockConnection": True,
                "blockTimeMS": 450,
            },
        ):
            with pytest.raises(NetworkTimeout) as caught:
                await InventoryItem.find({"name": "alpha"}).count()
            _assert_wrapped(caught, NetworkTimeout)
    finally:
        cleanup: AsyncMongoClient = AsyncMongoClient(server_dsn())
        try:
            await cleanup.drop_database(db_name)
        finally:
            await cleanup.close()
        await client.close()


# --- 65-bit integer OverflowDriverError -------------------------------------


async def _overflow_insert(doc: CachedCounter) -> None:
    await CachedCounter(total=OVERFLOW_VALUE).insert()


async def _overflow_insert_many(doc: CachedCounter) -> None:
    await CachedCounter.insert_many([CachedCounter(total=OVERFLOW_VALUE)])


async def _overflow_replace(doc: CachedCounter) -> None:
    doc.total = OVERFLOW_VALUE
    await doc.replace()


async def _overflow_save(doc: CachedCounter) -> None:
    doc.total = OVERFLOW_VALUE
    await doc.save()


async def _overflow_set(doc: CachedCounter) -> None:
    await doc.set({CachedCounter.total: OVERFLOW_VALUE})


async def _overflow_update_query(doc: CachedCounter) -> None:
    await CachedCounter.find_one(CachedCounter.id == doc.id).update(
        Set({CachedCounter.total: OVERFLOW_VALUE})
    )


async def _overflow_bulk_writer(doc: CachedCounter) -> None:
    async with BulkWriter() as bulk:
        await CachedCounter.insert_one(
            CachedCounter(total=OVERFLOW_VALUE), bulk_writer=bulk
        )


async def _overflow_delete_query(doc: CachedCounter) -> None:
    await CachedCounter.find(CachedCounter.total == OVERFLOW_VALUE).delete()


OVERFLOW_WRITES = [
    _overflow_insert,
    _overflow_insert_many,
    _overflow_replace,
    _overflow_save,
    _overflow_set,
    _overflow_update_query,
    _overflow_bulk_writer,
    _overflow_delete_query,
]


@pytest.mark.parametrize("write", OVERFLOW_WRITES, ids=lambda fn: fn.__name__)
async def test_write_of_65_bit_int_raises_overflow_driver_error(write):
    async with init(CachedCounter):
        stored = await CachedCounter(total=1).insert()
        with pytest.raises(driver_errors.OverflowDriverError) as caught:
            await write(stored)
        error = caught.value
        assert isinstance(error, OverflowError)
        assert isinstance(error, ExternalError)
        assert isinstance(error, BeanieError)
        assert type(error.__cause__) is OverflowError
        assert str(OVERFLOW_VALUE) not in str(error)
        assert error.beanie_hint == (
            "MongoDB stores an integer in 8 bytes (64 bits). Use a smaller "
            "number, or keep this one as a string or a Decimal."
        )
        assert error.beanie_code == "integer_overflow"


async def test_overflow_write_leaves_stored_row_unchanged_and_clears_cache():
    async with init(CachedCounter):
        stored = await CachedCounter(total=1).insert()
        with pytest.raises(driver_errors.OverflowDriverError):
            await _overflow_save(stored)
        row = await CachedCounter.get_pymongo_collection().find_one(
            {"_id": stored.id}
        )
        assert row is not None
        assert row["total"] == 1

        assert [c.total for c in await CachedCounter.find_all().to_list()] == [
            1
        ]
        await CachedCounter.get_pymongo_collection().update_one(
            {"_id": stored.id}, {"$set": {"total": 2}}
        )
        assert [c.total for c in await CachedCounter.find_all().to_list()] == [
            1
        ]
        with pytest.raises(driver_errors.OverflowDriverError):
            await _overflow_insert(stored)
        assert [c.total for c in await CachedCounter.find_all().to_list()] == [
            2
        ]


def test_overflow_driver_error_table_entry_and_pickle():
    assert OverflowError in driver_errors.WRAPPED_DRIVER_CLASSES
    assert (
        driver_errors.wrapped_class(OverflowError)
        is driver_errors.OverflowDriverError
    )
    assert driver_errors.OverflowDriverError.driver_class is OverflowError
    wrapped = driver_errors.wrap(
        OverflowError("MongoDB can only handle up to 8-byte ints")
    )
    assert type(wrapped) is driver_errors.OverflowDriverError
    assert str(wrapped) == "integer overflow"
    unpickled = pickle.loads(pickle.dumps(wrapped))
    assert type(unpickled) is driver_errors.OverflowDriverError
    assert unpickled.args == ("integer overflow",)
