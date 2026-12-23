from abc import ABC
from collections.abc import Sequence
from typing import Any

from beanie._odm.operators.find import (
    BaseFindOperator,
    is_exact_int,
    is_sequence,
    refuse_bad_field,
)
from beanie.exceptions import QueryError

_TYPE_HINT = (
    "Pass a BSON type name (such as 'string'), a BSON type number, or a "
    "non-empty list of them."
)


def _check_bson_type_item(value: Any) -> None:
    if is_exact_int(value):
        return
    if isinstance(value, str):
        if not value:
            raise QueryError(
                "Type cannot take an empty string as a BSON type name",
                hint=_TYPE_HINT,
            )
        return
    raise QueryError(
        f"Type needs a BSON type name (str) or number (int), got {type(value).__name__}",
        hint=_TYPE_HINT,
    )


class BaseFindElementOperator(BaseFindOperator, ABC): ...


class Exists(BaseFindElementOperator):
    """
    `$exists` matches documents that have the field (value True, the
    default) or that do not have it (False).

    Example:

    ```python
    class Sensor(Document):
        reading: float | None = None

    Exists(Sensor.reading, False)
    ```

    The operator produces:

    ```python
    {"reading": {"$exists": False}}
    ```

    :param field: the field to look for
    :param value: True matches documents with the field, False those
        without it

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/exists/>
    """

    def __init__(
        self,
        field,
        value: bool = True,
    ):
        refuse_bad_field("Exists", field)
        if not isinstance(value, bool):
            raise QueryError(
                f"Exists needs True or False, got {type(value).__name__}",
                hint="Pass True or False, for example Exists(Sensor.reading, False).",
            )
        self._hold(field=field)
        self._hold(value=value)


class Type(BaseFindElementOperator):
    """
    `$type` matches documents where the field holds a value of the given
    BSON type.

    Example:

    ```python
    class Sensor(Document):
        reading: float

    Type(Sensor.reading, "double")
    ```

    The operator produces:

    ```python
    {"reading": {"$type": "double"}}
    ```

    :param field: the field to check
    :param types: a BSON type name such as `"decimal"` or `"string"`, a
        type number, or several of them in a list

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/type/>
    """

    def __init__(self, field, types: str | int | Sequence[str | int]):
        refuse_bad_field("Type", field)
        if is_sequence(types):
            if not types:
                raise QueryError(
                    "Type list cannot be empty",
                    hint=_TYPE_HINT,
                )
            for item in types:
                _check_bson_type_item(item)
        else:
            _check_bson_type_item(types)
        self._hold(field=field)
        self._hold(types=types)
