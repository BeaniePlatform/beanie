"""Contract tests for the wrapped driver error table, naming rules, connection
subclasses, refused()/pickling, field-name isolation, and raw-error containment."""

import inspect
import pickle
import sys
from types import ModuleType

import bson.errors as bson_errors
import pymongo.errors as pymongo_errors
import pytest
from pymongo import AsyncMongoClient, IndexModel

from beanie import Document
from beanie._modes import Mode
from beanie._odm.utils import driver_errors
from beanie._odm.utils.driver_errors import (
    _WRAPPERS,
    CONNECTION_HINT,
    DRIVER_CALL_ERRORS,
    WRAPPED_DRIVER_CLASSES,
    refused,
    wrap,
    wrapped_class,
)
from beanie.auth import MongoThrottle
from beanie.exceptions import (
    BeanieError,
    DatabaseRefusedError,
    ExternalError,
    UsageError,
)
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.contract


# --- inline driver class discovery (no shared helper module) ----------------


def _public_driver_classes(module: ModuleType) -> set[type[Exception]]:
    return {
        value
        for name, value in vars(module).items()
        if not name.startswith("_")
        and inspect.isclass(value)
        and issubclass(value, Exception)
        and value.__module__.split(".")[0] in ("pymongo", "bson")
    }


DRIVER_CLASSES: list[type[Exception]] = sorted(
    _public_driver_classes(pymongo_errors)
    | _public_driver_classes(bson_errors),
    key=lambda cls: cls.__name__,
)

ROOTS = (pymongo_errors.PyMongoError, bson_errors.BSONError)
ROOT_NAMES = {"PyMongoError": "DriverError", "BSONError": "BsonDriverError"}
BEANIE_ERROR_FIELDS = (
    "beanie_hint",
    "beanie_code",
    "database",
    "collection",
    "document_id",
    "field",
)


def _group_of(cls: type[Exception]) -> type | None:
    for parent in cls.__mro__:
        if parent in _WRAPPERS and parent not in ROOTS:
            return parent
    return None


def _expected_wrapper_name(driver_class: type) -> str:
    name = driver_class.__name__
    if name in ROOT_NAMES:
        return ROOT_NAMES[name]
    for ending in ("Error", "Exception"):
        if name.endswith(ending):
            name = name[: -len(ending)]
            break
    return f"{name}DriverError"


def _make_driver_error(driver_class: type[Exception]) -> Exception:
    error = driver_class.__new__(driver_class)
    error.args = ("boom",)
    return error


# --- local domain models ----------------------------------------------------


class ReservationSlot(Document):
    number: int
    note: str = ""

    class Settings:
        indexes = [IndexModel([("number", 1)], unique=True)]


# --- table completeness & naming rules --------------------------------------


def test_public_driver_classes_discovery_finds_core_errors():
    names = {cls.__name__ for cls in DRIVER_CLASSES}
    assert {
        "PyMongoError",
        "BSONError",
        "OperationFailure",
        "InvalidDocument",
        "InvalidId",
    } <= names


@pytest.mark.parametrize("cls", DRIVER_CLASSES, ids=lambda cls: cls.__name__)
def test_every_public_driver_class_has_a_group_below_the_roots(cls):
    if cls in ROOTS:
        pytest.skip("a root is the default fallback, not a group")
    assert _group_of(cls) is not None, (
        f"{cls.__module__}.{cls.__name__} has no wrapper and no group in "
        "_WRAPPERS"
    )


def test_required_driver_groups_are_in_wrappers_table():
    wanted = {
        pymongo_errors.ConnectionFailure,
        pymongo_errors.ConfigurationError,
        pymongo_errors.EncryptionError,
        pymongo_errors.InvalidOperation,
        bson_errors.InvalidId,
        bson_errors.InvalidBSON,
        bson_errors.InvalidDocument,
    }
    assert wanted <= set(_WRAPPERS)


@pytest.mark.parametrize("cls", DRIVER_CLASSES, ids=lambda cls: cls.__name__)
def test_every_wrapper_is_external_error_and_its_driver_class(cls):
    wrapper = wrapped_class(cls)
    assert issubclass(wrapper, ExternalError)
    assert issubclass(wrapper, BeanieError)
    driver = next(key for key, value in _WRAPPERS.items() if value is wrapper)
    assert issubclass(wrapper, driver)
    assert issubclass(cls, driver)


def test_every_wrapped_class_is_defined_statically_and_named_by_rule():
    for driver_class in WRAPPED_DRIVER_CLASSES:
        wrapper = wrapped_class(driver_class)
        assert wrapper is _WRAPPERS[driver_class]
        module = sys.modules[wrapper.__module__]
        assert module.__dict__[wrapper.__name__] is wrapper
        expected = _expected_wrapper_name(driver_class)
        assert wrapper.__name__ == expected
        assert wrapper.__qualname__ == expected
        assert wrapper.__name__ != driver_class.__name__
        assert wrapper.__name__.endswith("DriverError")
        assert wrapper.driver_class is driver_class
        assert getattr(driver_errors, wrapper.__name__) is wrapper


def test_wrapped_driver_classes_are_public_driver_classes_or_overflow():
    assert set(WRAPPED_DRIVER_CLASSES) - {OverflowError} <= set(DRIVER_CLASSES)
    assert all(
        issubclass(cls, DRIVER_CALL_ERRORS) for cls in WRAPPED_DRIVER_CLASSES
    )


def test_old_wrapper_names_are_not_kept_as_aliases():
    for driver_class in _WRAPPERS:
        old = driver_class.__name__
        if old in ROOT_NAMES:
            continue
        assert old not in vars(driver_errors), old
        assert f"{old}Error" not in vars(driver_errors), f"{old}Error"


@pytest.mark.parametrize(
    "wrapper", sorted(_WRAPPERS.values(), key=lambda cls: cls.__name__)
)
def test_every_wrapper_has_valid_code_and_hint(wrapper):
    assert isinstance(wrapper.beanie_code, str)
    assert wrapper.beanie_code
    assert wrapper.beanie_code == wrapper.beanie_code.lower()
    assert " " not in wrapper.beanie_code
    assert isinstance(wrapper.beanie_hint, str)
    assert wrapper.beanie_hint


def test_wrapper_beanie_codes_are_unique():
    codes = [wrapper.beanie_code for wrapper in _WRAPPERS.values()]
    assert len(codes) == len(set(codes))


@pytest.mark.parametrize("cls", DRIVER_CLASSES, ids=lambda cls: cls.__name__)
def test_no_driver_class_collides_with_beanie_error_field_names(cls):
    for field_name in BEANIE_ERROR_FIELDS:
        for base in cls.__mro__:
            if base is object:
                continue
            assert field_name not in base.__dict__, (
                f"{cls.__name__} defines colliding attribute {field_name!r}"
            )


class FutureDriverError(pymongo_errors.PyMongoError):
    """Simulates a subclass added by a future pymongo version."""


class FutureBsonError(bson_errors.BSONError):
    """Simulates a subclass added by a future bson version."""


@pytest.mark.parametrize(
    "cls, expected_text",
    [(FutureDriverError, "driver failed"), (FutureBsonError, "bson failed")],
)
def test_unknown_future_driver_subclass_falls_back_to_root_wrapper(
    cls, expected_text
):
    error = wrap(cls("new in a later driver"))
    assert isinstance(error, ExternalError)
    assert isinstance(error, cls.__mro__[1])
    assert error.args == (expected_text,)


def test_non_driver_class_has_no_wrapper():
    with pytest.raises(UsageError, match="no wrapper for ValueError"):
        wrapped_class(ValueError)


@pytest.mark.parametrize(
    "driver_class", list(_WRAPPERS), ids=lambda cls: cls.__name__
)
def test_wrapped_instance_is_caught_by_driver_class_and_beanie_error(
    driver_class,
):
    error = wrap(_make_driver_error(driver_class))
    assert isinstance(error, ExternalError)
    with pytest.raises(driver_class):
        raise error
    with pytest.raises(BeanieError):
        raise error


# --- connection failure subclasses ------------------------------------------


CONNECTION_SUBCLASSES = [
    pymongo_errors.AutoReconnect,
    pymongo_errors.NotPrimaryError,
    pymongo_errors.WaitQueueTimeoutError,
]

CONNECTION_TEXT = {
    pymongo_errors.AutoReconnect: "connection lost",
    pymongo_errors.NotPrimaryError: "not primary",
    pymongo_errors.WaitQueueTimeoutError: "pool wait timeout",
}

CONNECTION_CODES = {
    pymongo_errors.AutoReconnect: "connection_lost",
    pymongo_errors.NotPrimaryError: "not_primary",
    pymongo_errors.WaitQueueTimeoutError: "pool_wait_timeout",
}

LOST_CONNECTION_CLASSES = [
    cls
    for cls in DRIVER_CLASSES
    if issubclass(cls, pymongo_errors.ConnectionFailure)
]


@pytest.mark.parametrize(
    "cls", LOST_CONNECTION_CLASSES, ids=lambda cls: cls.__name__
)
def test_every_connection_failure_class_uses_connection_hint(cls):
    assert wrapped_class(cls).beanie_hint == CONNECTION_HINT


@pytest.mark.parametrize(
    "driver_class", CONNECTION_SUBCLASSES, ids=lambda cls: cls.__name__
)
def test_connection_subclasses_have_dedicated_wrappers_under_connection_group(
    driver_class,
):
    wrapper = wrapped_class(driver_class)
    assert _group_of(driver_class) is driver_class
    assert wrapper is not wrapped_class(pymongo_errors.ConnectionFailure)
    assert issubclass(wrapper, driver_class)
    assert issubclass(wrapper, pymongo_errors.ConnectionFailure)
    assert issubclass(wrapper, wrapped_class(pymongo_errors.ConnectionFailure))
    assert issubclass(wrapper, ExternalError)
    assert issubclass(wrapper, BeanieError)

    error = wrap(driver_class("the text of the driver"))
    assert isinstance(error, driver_class)
    assert isinstance(error, ExternalError)
    assert str(error) == CONNECTION_TEXT[driver_class]
    assert error.beanie_hint == CONNECTION_HINT
    assert error.beanie_code == CONNECTION_CODES[driver_class]


def test_connection_siblings_do_not_catch_each_other():
    with pytest.raises(pymongo_errors.AutoReconnect) as caught:
        raise wrap(pymongo_errors.AutoReconnect("lost"))
    assert not isinstance(caught.value, pymongo_errors.NotPrimaryError)
    assert not isinstance(caught.value, pymongo_errors.WaitQueueTimeoutError)


# --- refused() and pickling -------------------------------------------------


async def test_refused_and_wrap_preserve_driver_fields_and_pickle():
    async with scratch_database("refused") as database:
        with pytest.raises(pymongo_errors.OperationFailure) as info:
            await database.command({"noSuchCommand": 1})
        original = info.value

    made = refused(
        original, "the database refused", hint="look in the log", code="x_code"
    )
    assert isinstance(made, pymongo_errors.OperationFailure)
    assert isinstance(made, ExternalError)
    assert str(made) == "the database refused"
    assert made.message == "the database refused"
    assert made.beanie_hint == "look in the log"
    assert made.beanie_code == "x_code"
    assert made.code == original.code
    assert isinstance(made.code, int)
    assert made.details == original.details
    assert made.details is not None
    assert made.details["codeName"] == original.details["codeName"]
    assert made.timeout == original.timeout

    unpickled_refused = pickle.loads(pickle.dumps(made))
    assert type(unpickled_refused) is type(made)
    assert unpickled_refused.args == ("the database refused",)
    assert unpickled_refused.beanie_hint == "look in the log"
    assert unpickled_refused.beanie_code == "x_code"
    assert unpickled_refused.code == original.code
    assert unpickled_refused.details == original.details

    wrapped = wrap(original)
    assert wrapped.code == original.code
    assert isinstance(wrapped.code, int)
    unpickled_wrapped = pickle.loads(pickle.dumps(wrapped))
    assert unpickled_wrapped.code == original.code
    assert unpickled_wrapped.details == original.details


def test_driver_error_without_server_code_has_no_code_attribute():
    error = wrap(pymongo_errors.ConnectionFailure("down"))
    assert isinstance(error, ExternalError)
    assert not hasattr(error, "code")
    assert error.beanie_hint == CONNECTION_HINT
    assert error.beanie_code == "connection_failed"


# --- real server: dual catch & raw error never leaves -----------------------


async def test_duplicate_key_and_refused_command_are_caught_by_driver_and_external():
    async with init(ReservationSlot):
        await ReservationSlot(number=1).insert()

        for kind in (pymongo_errors.DuplicateKeyError, ExternalError):
            with pytest.raises(kind) as info:
                await ReservationSlot(number=1).insert()
            error = info.value
            assert isinstance(error, pymongo_errors.DuplicateKeyError)
            assert isinstance(error, ExternalError)
            assert isinstance(error, BeanieError)
            assert isinstance(
                error.__cause__, pymongo_errors.DuplicateKeyError
            )
            assert type(error.__cause__).__module__.startswith("pymongo")
            assert error.code == 11000
            assert error.beanie_code == "duplicate_key"
            assert error.beanie_hint == (
                "The database or the driver refused the call. The error of "
                "the driver is in __cause__."
            )

        with pytest.raises(pymongo_errors.OperationFailure) as info:
            await ReservationSlot.find({"$expr": {"$nope": 1}}).to_list()
        assert isinstance(info.value, ExternalError)
        assert isinstance(
            info.value.__cause__, pymongo_errors.OperationFailure
        )


def _dead_client() -> tuple[AsyncMongoClient, str]:
    db_name = unique_database_name("dead")
    client: AsyncMongoClient = AsyncMongoClient(
        closed_dsn(db_name, timeout_ms=200)
    )
    return client, db_name


async def _find_refused(client: AsyncMongoClient, db_name: str) -> None:
    await ReservationSlot.find({"$expr": {"$nope": 1}}).to_list()


async def _find_unencodable(client: AsyncMongoClient, db_name: str) -> None:
    await ReservationSlot.find({"a\x00b": 1}).to_list()


async def _find_closed(client: AsyncMongoClient, db_name: str) -> None:
    await client.close()
    await ReservationSlot.find_one(ReservationSlot.number == 1)


async def _find_unreachable(client: AsyncMongoClient, db_name: str) -> None:
    dead, dead_name = _dead_client()
    try:
        await init_on(dead[dead_name], ReservationSlot, fast_start=True)
        await ReservationSlot.find_one(ReservationSlot.number == 1)
    finally:
        await dead.close()


async def _save_duplicate(client: AsyncMongoClient, db_name: str) -> None:
    await ReservationSlot(number=1).insert()


async def _save_too_big(client: AsyncMongoClient, db_name: str) -> None:
    await ReservationSlot(number=2, note="x" * (17 * 1024 * 1024)).insert()


async def _many_duplicate(client: AsyncMongoClient, db_name: str) -> None:
    await ReservationSlot.insert_many(
        [ReservationSlot(number=1), ReservationSlot(number=3)]
    )


async def _many_unreachable(client: AsyncMongoClient, db_name: str) -> None:
    dead, dead_name = _dead_client()
    try:
        await init_on(dead[dead_name], ReservationSlot, fast_start=True)
        await ReservationSlot.insert_many([ReservationSlot(number=7)])
    finally:
        await dead.close()


async def _access_refused(client: AsyncMongoClient, db_name: str) -> None:
    service = DataService(
        client[db_name],
        Policy(mode=Mode.FULL),
        models={"ReservationSlot": ReservationSlot},
    )
    await service.find(
        ReservationSlot.get_pymongo_collection().name,
        {"$expr": {"$nope": 1}},
    )


async def _access_unreachable(client: AsyncMongoClient, db_name: str) -> None:
    dead, dead_name = _dead_client()
    try:
        await init_on(dead[dead_name], ReservationSlot, fast_start=True)
        service = DataService(
            dead[dead_name],
            Policy(mode=Mode.FULL),
            models={"ReservationSlot": ReservationSlot},
        )
        await service.find("ReservationSlot", {})
    finally:
        await dead.close()


async def _auth_unreachable(client: AsyncMongoClient, db_name: str) -> None:
    dead, dead_name = _dead_client()
    try:
        await MongoThrottle(dead[dead_name]).wait("anna", None)
    finally:
        await dead.close()


async def _auth_closed(client: AsyncMongoClient, db_name: str) -> None:
    await client.close()
    await MongoThrottle(client[db_name]).wait("anna", None)


async def _init_unreachable(client: AsyncMongoClient, db_name: str) -> None:
    dead, dead_name = _dead_client()
    try:
        await init_on(dead[dead_name], ReservationSlot)
    finally:
        await dead.close()


async def _init_closed(client: AsyncMongoClient, db_name: str) -> None:
    await client.close()
    await init_on(client[db_name], ReservationSlot)


CONTAINMENT_CASES = [
    ("find", "refused", _find_refused, pymongo_errors.OperationFailure),
    ("find", "unencodable", _find_unencodable, bson_errors.InvalidDocument),
    ("find", "closed", _find_closed, pymongo_errors.InvalidOperation),
    (
        "find",
        "unreachable",
        _find_unreachable,
        pymongo_errors.ServerSelectionTimeoutError,
    ),
    ("save", "duplicate", _save_duplicate, pymongo_errors.DuplicateKeyError),
    ("save", "too big", _save_too_big, bson_errors.InvalidDocument),
    (
        "insert_many",
        "duplicate",
        _many_duplicate,
        pymongo_errors.BulkWriteError,
    ),
    (
        "insert_many",
        "unreachable",
        _many_unreachable,
        pymongo_errors.ServerSelectionTimeoutError,
    ),
    ("access", "refused", _access_refused, pymongo_errors.OperationFailure),
    (
        "access",
        "unreachable",
        _access_unreachable,
        pymongo_errors.ServerSelectionTimeoutError,
    ),
    (
        "auth",
        "unreachable",
        _auth_unreachable,
        pymongo_errors.ServerSelectionTimeoutError,
    ),
    ("auth", "closed", _auth_closed, pymongo_errors.InvalidOperation),
    (
        "init",
        "unreachable",
        _init_unreachable,
        pymongo_errors.ServerSelectionTimeoutError,
    ),
    ("init", "closed", _init_closed, pymongo_errors.InvalidOperation),
]


@pytest.mark.parametrize(
    "call, failure, trigger, driver_class",
    CONTAINMENT_CASES,
    ids=[f"{case[0]}-{case[1]}" for case in CONTAINMENT_CASES],
)
async def test_raw_driver_error_never_leaves_beanie(
    call, failure, trigger, driver_class
):
    db_name = unique_database_name("contain")
    client: AsyncMongoClient = AsyncMongoClient(
        server_dsn(), serverSelectionTimeoutMS=300
    )
    try:
        await init_on(client[db_name], ReservationSlot)
        await ReservationSlot(number=1).insert()

        with pytest.raises(Exception) as info:
            await trigger(client, db_name)
        error = info.value
        assert isinstance(error, BeanieError), type(error)
        assert isinstance(error, ExternalError), type(error)
        if call == "access":
            assert isinstance(error, DatabaseRefusedError), type(error)
            assert error.beanie_code == "database_failed"
        else:
            assert isinstance(error, driver_class), type(error)
        assert not type(error).__module__.startswith(("pymongo", "bson"))
        assert isinstance(error.__cause__, driver_class)
    finally:
        cleanup: AsyncMongoClient = AsyncMongoClient(server_dsn())
        try:
            await cleanup.drop_database(db_name)
        finally:
            await cleanup.close()
        await client.close()


async def test_bulk_write_and_duplicate_key_driver_errors_are_exported():
    import beanie.exceptions as exceptions

    assert "BulkWriteDriverError" in exceptions.__all__
    assert "DuplicateKeyDriverError" in exceptions.__all__

    bulk_err_cls = exceptions.BulkWriteDriverError
    dup_err_cls = exceptions.DuplicateKeyDriverError

    assert bulk_err_cls is driver_errors.BulkWriteDriverError
    assert dup_err_cls is driver_errors.DuplicateKeyDriverError
    assert bulk_err_cls.__module__ == "beanie.exceptions"
    assert dup_err_cls.__module__ == "beanie.exceptions"
    assert issubclass(bulk_err_cls, ExternalError)
    assert issubclass(bulk_err_cls, pymongo_errors.BulkWriteError)
    assert issubclass(dup_err_cls, ExternalError)
    assert issubclass(dup_err_cls, pymongo_errors.DuplicateKeyError)

    async with init(ReservationSlot):
        await ReservationSlot(number=10).insert()

        with pytest.raises(dup_err_cls) as dup_info:
            await ReservationSlot(number=10).insert()
        assert dup_info.value.beanie_code == "duplicate_key"

        with pytest.raises(bulk_err_cls) as bulk_info:
            await ReservationSlot.insert_many(
                [ReservationSlot(number=10), ReservationSlot(number=11)]
            )
        assert bulk_info.value.beanie_code == "bulk_write_failed"
