"""Driver wrapper base and the two public driver errors exported from
`beanie.exceptions`."""

from typing import Any, cast

import pymongo.errors as pymongo_errors

from beanie.exceptions._core import ExternalError


class _Wrapped:
    """What every wrapped class shares: the way it is pickled."""

    driver_class: type[Exception]
    beanie_hint: str | None = (
        "The database or the driver refused the call. The error of the "
        "driver is in __cause__."
    )

    def __reduce__(self) -> tuple[Any, ...]:
        error = cast("Exception", self)
        return _rebuild, (type(error), error.args, dict(error.__dict__))


def _rebuild(
    wrapper: type[Exception], args: tuple[Any, ...], state: dict[str, Any]
) -> Exception:
    """Pickling: the wrapped error again, with its message and fields."""
    return _copy_into(wrapper, args, state)


def _copy_into(
    wrapper: type[Exception], args: tuple[Any, ...], state: dict[str, Any]
) -> Exception:
    """An instance of `wrapper` with the arguments and the fields given. The
    constructors of the driver errors have different signatures, so the copy
    does not call them."""
    copy = wrapper.__new__(wrapper)
    copy.args = args
    copy.__dict__.update(state)
    if "_message" in copy.__dict__:
        # the driver keeps the text it was made with in this field: it is the
        # text of the wrapper now, never the text of the driver
        copy.__dict__["_message"] = str(args[0])
    return copy


class BulkWriteDriverError(
    _Wrapped, ExternalError, pymongo_errors.BulkWriteError
):
    beanie_code = "bulk_write_failed"
    driver_class = pymongo_errors.BulkWriteError


class DuplicateKeyDriverError(
    _Wrapped, ExternalError, pymongo_errors.DuplicateKeyError
):
    beanie_code = "duplicate_key"
    driver_class = pymongo_errors.DuplicateKeyError
