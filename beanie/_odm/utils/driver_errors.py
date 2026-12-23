"""Driver errors, wrapped in a class that is also an `ExternalError`.

A server or driver problem that reaches the user from the ODM (a duplicate
key, a refused command, a timeout) is raised as a class that derives from
both `beanie.exceptions.ExternalError` and the class of the driver. So

    except DuplicateKeyError          # as before
    except ExternalError              # one except for every outside failure
    except BeanieError                # any error of Beanie

all catch it. The original error is kept as `__cause__`. The fields of the
driver (`code`, `details`, ...) are the original ones. The text is not: it is
short and fixed, the kind of the error and the code of the server, for example
`duplicate key (code 11000)`. The text of the driver can hold the value of a
key or of a filter, so it is only in `__cause__`, where a full traceback and a
person who looks for it find it.

`DRIVER_ERRORS` lists the two roots of the driver, `PyMongoError` and
`BSONError`: every error of the driver or of bson is an error of Beanie, also
a class a later version of the driver adds. `DRIVER_CALL_ERRORS` adds the
built-in `OverflowError`, which the driver raises, not an error of its own,
when a document that is written holds an int over 64 bits.
It is for a `try` that stands round ONE call of the driver of a write and
nothing else: an `OverflowError` of our own code or of the code of the user
(the arithmetic of a date) is no failure of the driver, so `wrap_driver_errors`
and the reads use `DRIVER_ERRORS`.

Every wrapped class is written out below: one for each public class of
`pymongo.errors` and `bson.errors` or for a group of them (`ConnectionFailure`
covers `AutoReconnect`, `NotPrimaryError` and the rest). No class is made at
run time. A driver error of a class that is not written out is raised as the
wrapper of its nearest parent that is, at worst of the root. To wrap one more
driver class, write its class here and add it to `_WRAPPERS`. A test checks
that no public class of the driver is left to the roots.
"""

import functools
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, NoReturn, ParamSpec, TypeVar, cast

import bson.errors as bson_errors
import pymongo.errors as pymongo_errors

from beanie._odm.utils.error_context import with_place
from beanie._odm.utils.sensitive_namespaces import hide_values
from beanie.exceptions import ExternalError, UsageError
from beanie.exceptions._driver import (
    BulkWriteDriverError,
    DuplicateKeyDriverError,
    _copy_into,
    _Wrapped,
)

DRIVER_ERRORS: tuple[type[Exception], ...] = (
    pymongo_errors.PyMongoError,
    bson_errors.BSONError,
)
DRIVER_CALL_ERRORS: tuple[type[Exception], ...] = (
    *DRIVER_ERRORS,
    OverflowError,
)

P = ParamSpec("P")
R = TypeVar("R")


CONNECTION_HINT = (
    "Check that the server is running and that the address and the "
    "network are right."
)


class ClientBulkWriteDriverError(
    _Wrapped, ExternalError, pymongo_errors.ClientBulkWriteException
):
    beanie_code = "client_bulk_write_failed"
    driver_class = pymongo_errors.ClientBulkWriteException


class CursorNotFoundDriverError(
    _Wrapped, ExternalError, pymongo_errors.CursorNotFound
):
    beanie_code = "cursor_not_found"
    driver_class = pymongo_errors.CursorNotFound


class ExecutionTimeoutDriverError(
    _Wrapped, ExternalError, pymongo_errors.ExecutionTimeout
):
    beanie_code = "execution_timeout"
    driver_class = pymongo_errors.ExecutionTimeout


class NetworkTimeoutDriverError(
    _Wrapped, ExternalError, pymongo_errors.NetworkTimeout
):
    beanie_code = "network_timeout"
    beanie_hint: str | None = CONNECTION_HINT
    driver_class = pymongo_errors.NetworkTimeout


class OperationFailureDriverError(
    _Wrapped, ExternalError, pymongo_errors.OperationFailure
):
    beanie_code = "operation_failed"
    driver_class = pymongo_errors.OperationFailure


class ServerSelectionTimeoutDriverError(
    _Wrapped, ExternalError, pymongo_errors.ServerSelectionTimeoutError
):
    beanie_code = "server_selection_timeout"
    beanie_hint: str | None = CONNECTION_HINT
    driver_class = pymongo_errors.ServerSelectionTimeoutError


class WTimeoutDriverError(
    _Wrapped, ExternalError, pymongo_errors.WTimeoutError
):
    beanie_code = "write_concern_timeout"
    driver_class = pymongo_errors.WTimeoutError


class WriteConcernDriverError(
    _Wrapped, ExternalError, pymongo_errors.WriteConcernError
):
    beanie_code = "write_concern_failed"
    driver_class = pymongo_errors.WriteConcernError


class WriteDriverError(_Wrapped, ExternalError, pymongo_errors.WriteError):
    beanie_code = "write_failed"
    driver_class = pymongo_errors.WriteError


class DriverError(_Wrapped, ExternalError, pymongo_errors.PyMongoError):
    """The root: a class of the driver that is not written out below."""

    beanie_code = "driver_failed"
    driver_class = pymongo_errors.PyMongoError


class BsonDriverError(_Wrapped, ExternalError, bson_errors.BSONError):
    """The root of bson: a class of bson that is not written out below."""

    beanie_code = "bson_failed"
    driver_class = bson_errors.BSONError


class CollectionInvalidDriverError(
    _Wrapped, ExternalError, pymongo_errors.CollectionInvalid
):
    beanie_code = "collection_invalid"
    driver_class = pymongo_errors.CollectionInvalid


class ConfigurationDriverError(
    _Wrapped, ExternalError, pymongo_errors.ConfigurationError
):
    beanie_code = "driver_configuration_invalid"
    driver_class = pymongo_errors.ConfigurationError


class ConnectionFailureDriverError(
    _Wrapped, ExternalError, pymongo_errors.ConnectionFailure
):
    """No connection: the group of the connection errors that have no class of
    their own (`AutoReconnect`, `NotPrimaryError` and `WaitQueueTimeoutError`
    have one)."""

    beanie_code = "connection_failed"
    driver_class: type[Exception] = pymongo_errors.ConnectionFailure
    beanie_hint: str | None = CONNECTION_HINT


class AutoReconnectDriverError(
    ConnectionFailureDriverError, pymongo_errors.AutoReconnect
):
    """The connection was lost and the driver may reconnect."""

    beanie_code = "connection_lost"
    beanie_hint: str | None = CONNECTION_HINT
    driver_class = pymongo_errors.AutoReconnect


class NotPrimaryDriverError(
    ConnectionFailureDriverError, pymongo_errors.NotPrimaryError
):
    """The server is not the primary any more (a failover)."""

    beanie_code = "not_primary"
    beanie_hint: str | None = CONNECTION_HINT
    driver_class = pymongo_errors.NotPrimaryError


class WaitQueueTimeoutDriverError(
    ConnectionFailureDriverError, pymongo_errors.WaitQueueTimeoutError
):
    """No connection of the pool became free in time."""

    beanie_code = "pool_wait_timeout"
    beanie_hint: str | None = CONNECTION_HINT
    driver_class = pymongo_errors.WaitQueueTimeoutError


class EncryptionDriverError(
    _Wrapped, ExternalError, pymongo_errors.EncryptionError
):
    beanie_code = "encryption_failed"
    driver_class = pymongo_errors.EncryptionError


class InvalidBSONDriverError(_Wrapped, ExternalError, bson_errors.InvalidBSON):
    beanie_code = "invalid_bson"
    driver_class = bson_errors.InvalidBSON


class InvalidDocumentDriverError(
    _Wrapped, ExternalError, bson_errors.InvalidDocument
):
    """A document bson cannot write (a value of a type it does not know, a
    document that is too big)."""

    beanie_code = "invalid_document"
    driver_class = bson_errors.InvalidDocument


class InvalidIdDriverError(_Wrapped, ExternalError, bson_errors.InvalidId):
    beanie_code = "invalid_id"
    driver_class = bson_errors.InvalidId


class InvalidNameDriverError(
    _Wrapped, ExternalError, pymongo_errors.InvalidName
):
    beanie_code = "invalid_name"
    driver_class = pymongo_errors.InvalidName


class InvalidOperationDriverError(
    _Wrapped, ExternalError, pymongo_errors.InvalidOperation
):
    """The call is not allowed now (a client that is closed, a session that
    ended)."""

    beanie_code = "invalid_operation"
    driver_class = pymongo_errors.InvalidOperation


class InvalidStringDataDriverError(
    _Wrapped, ExternalError, bson_errors.InvalidStringData
):
    beanie_code = "invalid_string_data"
    driver_class = bson_errors.InvalidStringData


class OverflowDriverError(_Wrapped, ExternalError, OverflowError):
    """An int over 64 bits in a document: bson cannot write it. The driver
    raises the built-in `OverflowError` for it, so this class derives from it
    too. The text is the short fixed one of the wrapper and holds no value of
    the document; the text of the driver stays in `__cause__`."""

    beanie_code = "integer_overflow"
    beanie_hint: str | None = (
        "MongoDB stores an integer in 8 bytes (64 bits). Use a smaller "
        "number, or keep this one as a string or a Decimal."
    )
    driver_class = OverflowError


class ProtocolDriverError(
    _Wrapped, ExternalError, pymongo_errors.ProtocolError
):
    beanie_code = "protocol_failed"
    driver_class = pymongo_errors.ProtocolError


_WRAPPERS: dict[type, type[Exception]] = {
    wrapper.driver_class: wrapper
    for wrapper in (
        # the roots: the default of a class that is not below
        DriverError,
        BsonDriverError,
        # the classes and groups
        AutoReconnectDriverError,
        BulkWriteDriverError,
        ClientBulkWriteDriverError,
        CollectionInvalidDriverError,
        ConfigurationDriverError,
        ConnectionFailureDriverError,
        CursorNotFoundDriverError,
        DuplicateKeyDriverError,
        EncryptionDriverError,
        ExecutionTimeoutDriverError,
        InvalidBSONDriverError,
        InvalidDocumentDriverError,
        InvalidIdDriverError,
        InvalidNameDriverError,
        InvalidOperationDriverError,
        InvalidStringDataDriverError,
        NetworkTimeoutDriverError,
        NotPrimaryDriverError,
        OperationFailureDriverError,
        OverflowDriverError,
        ProtocolDriverError,
        ServerSelectionTimeoutDriverError,
        WaitQueueTimeoutDriverError,
        WTimeoutDriverError,
        WriteConcernDriverError,
        WriteDriverError,
    )
}

# the driver classes that have a wrapper: the listed ones and their subclasses
WRAPPED_DRIVER_CLASSES: tuple[type[Exception], ...] = tuple(_WRAPPERS)


def wrapped_class(driver_class: type) -> type[Exception]:
    """The class that is both `ExternalError` and `driver_class`: the wrapper
    of the class itself, or else of its nearest parent that has one."""
    for parent in driver_class.__mro__:
        wrapper = _WRAPPERS.get(parent)
        if wrapper is not None:
            return wrapper
    raise UsageError(
        f"no wrapper for {driver_class.__name__}",
        hint="Give a class of the driver's errors (a subclass of "
        "pymongo.errors.PyMongoError).",
    )


def key_pattern_in(details: Mapping[str, Any]) -> frozenset[str]:
    """The names of the key that a write refused, from the `details` of a
    driver error or one item of its `writeErrors` (a duplicate key error
    carries them as `keyPattern`). Empty when the server did not say."""
    return frozenset(details.get("keyPattern") or {})


def key_pattern_of(
    error: pymongo_errors.DuplicateKeyError,
) -> frozenset[str]:
    """`key_pattern_in` of the details of a duplicate key error: the model
    code asks this and does not read the details of the driver itself."""
    return key_pattern_in(error.details or {})


def short_text(wrapper: type[Exception], error: Exception) -> str:
    """The text of a wrapped error: the name of its `beanie_code` and, when
    the server gave a number, the code (`duplicate key (code 11000)`). It has
    nothing of the text of the driver."""
    text = str(getattr(wrapper, "beanie_code", "")).replace("_", " ")
    code = getattr(error, "code", None)
    if isinstance(code, int):
        return f"{text} (code {code})"
    return text


def wrap(error: Exception) -> Exception:
    """The wrapped copy of a driver error: a short fixed text and the fields
    of the driver. The text of the driver stays in the error that is its
    `__cause__` (`reraise` and the callers raise the copy `from` it)."""
    wrapper = wrapped_class(type(error))
    # a key of a Sensitive field: the driver wrote its value in the error;
    # take it out of the error before the copy and the cause
    place = hide_values(error)
    text = short_text(wrapper, error)
    if place is not None:
        text = f"{text}, {place}"
    return _copy_into(wrapper, (text,), error.__dict__)


def with_text(error: Exception, text: str) -> Exception:
    """A new error of the same class with `text` in place of the first
    argument and the fields of `error`. A listed driver error comes back as
    its wrapped class. `error` itself is not changed: raise the new one
    `from` it."""
    hide_values(error)  # redact any Sensitive key values
    new_class = (
        wrapped_class(type(error))
        if isinstance(error, DRIVER_CALL_ERRORS)
        else type(error)
    )
    return _copy_into(new_class, (text, *error.args[1:]), error.__dict__)


def refused(
    error: Exception, text: str, *, hint: str, code: str
) -> ExternalError:
    """A wrapped driver error with a text, a hint and a code made by Beanie.
    It is `ExternalError` and the class of the driver, with the fields of the
    driver error, so `except OperationFailure as e: e.details` and
    `except PyMongoError` work and `e.code` is still the number of the
    server. The text is the new one; raise it `from` the driver error."""
    hide_values(error)  # redact any Sensitive key values
    fields = dict(error.__dict__)
    fields["beanie_hint"] = hint
    fields["beanie_code"] = code
    return cast(
        "ExternalError",
        _copy_into(wrapped_class(type(error)), (text,), fields),
    )


def reraise(error: Exception) -> NoReturn:
    """Raise `error` as a wrapped error (call it from an `except` block).
    An error that is wrapped already goes on as it is."""
    if isinstance(error, ExternalError):
        raise error
    raise wrap(error) from error


def wrap_driver_errors(
    function: Callable[P, Awaitable[R]],
) -> Callable[P, Awaitable[R]]:
    """Make an async function raise wrapped driver errors."""

    @functools.wraps(function)
    async def inner(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await function(*args, **kwargs)
        except DRIVER_ERRORS as error:
            reraise(with_place(error, **_place_of(args)))

    return inner


def _place_of(args: tuple[Any, ...]) -> dict[str, Any]:
    """The place of a wrapped call, from its first argument. The contract:
    the first argument is a document class (with `get_pymongo_collection`),
    a query (it holds the class in its `document_model` and may remember a
    database), or a step that holds a query as `source` (a Selection of
    linked_write); the place is the one of that model or query. Any other
    first argument (a pymongo database given to `init_beanie`, an
    initializer, an object of the auth part) has no place."""
    if not args:
        return {}
    owner = args[0]
    if isinstance(owner, type) and hasattr(owner, "get_pymongo_collection"):
        return {"model": owner}
    # vars(), not getattr: a pymongo database answers any name with a
    # collection
    attributes = vars(owner) if hasattr(owner, "__dict__") else {}
    if "source" in attributes:
        owner = attributes["source"]
        attributes = vars(owner) if hasattr(owner, "__dict__") else {}
    model = attributes.get("document_model")
    if model is None:
        return {}
    remembered = getattr(type(owner), "remembered_database", None)
    database = remembered(owner) if remembered is not None else None
    return {"model": model, "database": database}
