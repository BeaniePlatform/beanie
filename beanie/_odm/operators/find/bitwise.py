from typing import Any

from bson import Binary

from beanie._odm.fields import FieldRef
from beanie._odm.operators.find import (
    BaseFindOperator,
    is_exact_int,
    is_sequence,
    refuse_bad_field,
)
from beanie.exceptions import QueryError

_BITMASK_HINT = (
    "Pass a non-negative integer bitmask, bytes, or a non-empty list of "
    "non-negative bit positions."
)


def _check_bitmask(name: str, bitmask: Any) -> None:
    if isinstance(bitmask, (bytes, bytearray, Binary)):
        return
    if is_exact_int(bitmask):
        if bitmask < 0:
            raise QueryError(
                f"{name} bitmask must be a non-negative integer, got {bitmask!r}",
                hint=_BITMASK_HINT,
            )
        return
    if is_sequence(bitmask):
        if not bitmask:
            raise QueryError(
                f"{name} bitmask list cannot be empty",
                hint=_BITMASK_HINT,
            )
        for pos in bitmask:
            if not is_exact_int(pos) or pos < 0:
                raise QueryError(
                    f"{name} bit positions must be non-negative integers, "
                    f"got {pos!r} ({type(pos).__name__})",
                    hint=_BITMASK_HINT,
                )
        return
    raise QueryError(
        f"{name} bitmask must be a non-negative integer, bytes, or a list of "
        f"bit positions, got {type(bitmask).__name__}",
        hint=_BITMASK_HINT,
    )


class BaseFindBitwiseOperator(BaseFindOperator):
    bitmask: Any
    field: Any
    operator = ""

    def __init__(self, field: str | FieldRef, bitmask):
        name = type(self).__name__
        refuse_bad_field(name, field)
        _check_bitmask(name, bitmask)
        self._hold(field=field)
        self._hold(bitmask=bitmask)


class BitsAllClear(BaseFindBitwiseOperator):
    """
    `$bitsAllClear` matches documents in which the field has a 0 at every
    position that the mask sets.

    Example:

    ```python
    class Flags(Document):
        permissions: int

    BitsAllClear(Flags.permissions, 5)
    ```

    The operator produces:

    ```python
    {"permissions": {"$bitsAllClear": 5}}
    ```

    :param field: a field name or a model field that holds an integer
    :param bitmask: the mask, given as one integer or as several bit
    positions

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/bitsAllClear/>
    """

    operator = "$bitsAllClear"


class BitsAllSet(BaseFindBitwiseOperator):
    """
    `$bitsAllSet` matches documents in which the field has a 1 at every
    position that the mask sets.

    Example:

    ```python
    class Flags(Document):
        permissions: int

    BitsAllSet(Flags.permissions, 6)
    ```

    The operator produces:

    ```python
    {"permissions": {"$bitsAllSet": 6}}
    ```

    :param field: a field name or a model field that holds an integer
    :param bitmask: the mask, given as one integer or as several bit
    positions

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/bitsAllSet/>
    """

    operator = "$bitsAllSet"


class BitsAnyClear(BaseFindBitwiseOperator):
    """
    `$bitsAnyClear` matches documents in which the field has a 0 at one or
    more of the positions that the mask sets.

    Example:

    ```python
    class Flags(Document):
        permissions: int

    BitsAnyClear(Flags.permissions, 9)
    ```

    The operator produces:

    ```python
    {"permissions": {"$bitsAnyClear": 9}}
    ```

    :param field: a field name or a model field that holds an integer
    :param bitmask: the mask, given as one integer or as several bit
    positions

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/bitsAnyClear/>
    """

    operator = "$bitsAnyClear"


class BitsAnySet(BaseFindBitwiseOperator):
    """
    `$bitsAnySet` matches documents in which the field has a 1 at one or
    more of the positions that the mask sets.

    Example:

    ```python
    class Flags(Document):
        permissions: int

    BitsAnySet(Flags.permissions, 12)
    ```

    The operator produces:

    ```python
    {"permissions": {"$bitsAnySet": 12}}
    ```

    :param field: a field name or a model field that holds an integer
    :param bitmask: the mask, given as one integer or as several bit
    positions

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/bitsAnySet/>
    """

    operator = "$bitsAnySet"
