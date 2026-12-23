"""The driver arguments of a query in the form that each command wants.

A query keeps its driver arguments in the words of `find` (`max_time_ms`,
`hint` as a list of pairs). An `aggregate` (also how `count()` counts) and a
`distinct` of the driver send the extra arguments to the server as they are,
so the server needs its own words there: `maxTimeMS`, and a hint that is a
string or a document.
"""

import inspect
import re
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from pymongo.errors import OperationFailure

from beanie.exceptions import BeanieError, QueryError

# the driver arguments that an aggregation takes from the query that made it
PIPELINE_OPTIONS = ("collation", "hint", "max_time_ms", "maxTimeMS")


def for_command(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments for a command that is not a `find`: an aggregate, a
    count or a distinct. `max_time_ms` becomes `maxTimeMS`; a hint given as a
    list of (field, direction) pairs becomes a document."""
    made: dict[str, Any] = {}
    for name, value in arguments.items():
        if name == "max_time_ms":
            made["maxTimeMS"] = value
        elif name == "hint" and isinstance(value, list | tuple):
            made["hint"] = dict(value)
        else:
            made[name] = value
    return made


# The options of a `find` that only shape its cursor. A `distinct` and an
# `aggregate` (also how `count()` counts) have a different list of arguments
# and the server refuses these ones there.
CURSOR_OPTIONS = (
    "batch_size",
    "allow_disk_use",
    "no_cursor_timeout",
    "allow_partial_results",
    "cursor_type",
    "oplog_replay",
    "show_record_id",
    "return_key",
)
# the ones that an `aggregate` knows by another name
_AGGREGATE_NAMES = {
    "batch_size": "batchSize",
    "allow_disk_use": "allowDiskUse",
}


def for_read_command(
    arguments: Mapping[str, Any], *, aggregate: bool
) -> dict[str, Any]:
    """`for_command`, for a read of a query. The options of a cursor are
    dropped when the command has no cursor to shape (a count, a distinct, the
    count of a pipeline: the answer does not depend on them), and for an
    `aggregate` that returns rows `batch_size` and `allow_disk_use` get the
    name that it knows; the other options of a cursor have no meaning there.

    :param aggregate: the command is an `aggregate` that returns rows
    """
    made = for_command(arguments)
    for name in CURSOR_OPTIONS:
        if name in made:
            value = made.pop(name)
            if aggregate and name in _AGGREGATE_NAMES:
                made[_AGGREGATE_NAMES[name]] = value
    return made


def of_pipeline(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The driver arguments of a query that an aggregation made from it
    carries: the ones that mean the same in an aggregation."""
    return {
        name: value
        for name, value in arguments.items()
        if name in PIPELINE_OPTIONS
    }


def refuse_unknown_arguments(
    call: Callable[..., Any],
    arguments: Mapping[str, Any],
    *,
    where: str,
    own: Collection[str],
) -> None:
    """Refuse, before anything runs, a driver argument that the driver call
    `call` does not take. The names come from the signature of the call
    itself (no list of ours), so a name that a newer driver takes works at
    once. `own` are the parameters that Beanie sets itself: given as an
    argument they would clash.

    :param where: what the call is, for the text ("save()")
    :raises QueryError: a name that `call` does not take
    """
    parameters = inspect.signature(call).parameters
    if any(p.kind is p.VAR_KEYWORD for p in parameters.values()):
        return
    taken = set(parameters) - set(own) - {"self"}
    for name in arguments:
        if name in own:
            raise QueryError(
                f"{name!r} is set by Beanie itself in {where}: it cannot be "
                "given as a driver argument",
                hint=f"Remove {name!r} from the call; {where} sets it.",
            )
        if name not in taken:
            raise QueryError(
                f"the driver does not take the argument {name!r} of {where}",
                hint=f"Check the name {name!r} in the documentation of the "
                f"driver for {where}, or remove it.",
            )


_UNEXPECTED_KEYWORD = re.compile(r"unexpected keyword argument '([^']+)'")
# the code of the server for a field of a command that it does not know:
# "BSON field 'aggregate.foo' is an unknown field."
_UNKNOWN_FIELD_CODE = 40415
_UNKNOWN_FIELD = re.compile(r"BSON field '(?:[^']*\.)?([^'.]+)' is an unknown")


@contextmanager
def wrapping_unknown_options(
    where: str, options: Mapping[str, Any]
) -> Iterator[None]:
    """Run a call of the driver whose extra arguments are the free names in
    `options`: a name that the driver does not take (it raises a bare
    `TypeError`, "got an unexpected keyword argument") or that the server
    refuses as an unknown field of the command (code 40415) comes out as a
    `QueryError` with a hint, the driver error in `__cause__`. So does a
    `TypeError` that the code of the driver raises for a value of one of the
    arguments (`collation=5`). Any other error passes untouched.

    :param where: what the call is, for the text ("find()", "delete()")
    :param options: the free driver arguments that go to the call
    :raises QueryError: the driver or the server does not take one of the
        names in `options`
    """
    try:
        yield
    except BeanieError as error:
        # a write is already wrapped in a driver error of Beanie (its cause
        # is the error of the driver)
        refused = error.__cause__
        if isinstance(refused, OperationFailure):
            wrapped = _server_refusal(refused, where, options)
            if wrapped is not None:
                raise wrapped from refused
        raise
    except OperationFailure as error:
        wrapped = _server_refusal(error, where, options)
        if wrapped is None:
            raise
        raise wrapped from error
    except TypeError as error:
        found = _UNEXPECTED_KEYWORD.search(str(error))
        if found is not None and found.group(1) in options:
            name = found.group(1)
            raise QueryError(
                f"the driver does not take the argument {name!r} of "
                f"{where}: {error}",
                hint=f"Check the name {name!r} in the documentation of the "
                f"driver for {where}, or remove it.",
            ) from error
        if options and _raised_by_the_driver(error):
            # a name the driver knows, with a value it refuses
            names = ", ".join(repr(name) for name in options)
            raise QueryError(
                f"the driver refused an argument of {where}: {error}",
                hint=f"Check the values of the driver arguments {names} in "
                f"the documentation of the driver for {where}.",
            ) from error
        raise


def _raised_by_the_driver(error: BaseException) -> bool:
    """Whether the error was raised by the code of pymongo or bson, and not
    by code of the user or of Beanie that ran in the same call."""
    traceback = error.__traceback__
    if traceback is None:
        return False
    while traceback.tb_next is not None:
        traceback = traceback.tb_next
    module = traceback.tb_frame.f_globals.get("__name__", "")
    return module.split(".")[0] in ("pymongo", "bson")


def _server_refusal(
    error: OperationFailure, where: str, options: Mapping[str, Any]
) -> QueryError | None:
    """The `QueryError` for a server that refuses a name of `options` as an
    unknown field, or None for any other failure."""
    found = _UNKNOWN_FIELD.search(str(error))
    if (
        error.code != _UNKNOWN_FIELD_CODE
        or found is None
        or found.group(1) not in options
    ):
        return None
    name = found.group(1)
    return QueryError(
        f"the database does not take the argument {name!r} of {where} "
        f"(server code {error.code})",
        hint=f"Check the name {name!r} in the documentation of MongoDB "
        f"for {where}, or remove it.",
    )
