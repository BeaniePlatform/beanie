"""The validation context of data that comes from the database, in one place.

Beanie passes it when it reads a row, so a `Sensitive` value takes the masked
form back and a `StoredFile` takes its `id`, `size` and `content_type` as
stored. The data of a request does not have it. The key is a name, the context
is a read-only mapping that holds the key, and `is_stored_row` is the one
check that every field type uses."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

STORED_KEY = "beanie_stored"
SELF_VALIDATION_KEY = "beanie_self_validation"
STORED_CONTEXT: Mapping[str, bool] = MappingProxyType({STORED_KEY: True})
SELF_VALIDATION_CONTEXT: Mapping[str, bool] = MappingProxyType(
    {STORED_KEY: True, SELF_VALIDATION_KEY: True}
)


def is_stored_row(context: Any) -> bool:
    """Whether a validation context says that the data is a stored row. A
    context that is not a mapping (a list, a string, a number) says nothing."""
    return isinstance(context, Mapping) and context.get(STORED_KEY) is True


def is_self_validation(context: Any) -> bool:
    """Whether a validation context comes from in-memory `validate_self()`."""
    return (
        isinstance(context, Mapping)
        and context.get(SELF_VALIDATION_KEY) is True
    )
