"""A copy of the stages that a caller gives.

A query is immutable, so it must not hold the list or the dicts of the
caller: a change made after the call would change the query. The containers
are copied at every depth: `dict` (also `SON`, `OrderedDict` and any other
subclass) and `list` (and its subclasses) keep their type. A tuple of any
kind (also a named tuple) is copied as a plain tuple, and a Beanie expression
(`In`, `And`, ...) as its compiled dict, `copied(compile_node(value))`, so the
database sees the same stage. A field used as a key of a dict is its stored
path as text. Anything else is a value of the stage (a number, an `ObjectId`)
and is kept as it is.
"""

import copy
from typing import Any

from beanie._odm.fields.reference import FieldRef
from beanie._odm.operators import BaseOperator
from beanie._odm.operators.compile import compile_node


def copied(value: Any) -> Any:
    """A copy of the containers inside `value`, at every depth."""
    if isinstance(value, dict):
        mapping = copy.copy(value)
        mapping.clear()  # the same type, refilled in the same order
        for key, item in value.items():
            # a field as a key is its stored path, as the database reads it
            mapping[str(key) if isinstance(key, FieldRef) else key] = copied(
                item
            )
        return mapping
    if isinstance(value, list):
        sequence = copy.copy(value)
        sequence[:] = [copied(item) for item in value]
        return sequence
    if isinstance(value, tuple):
        return tuple(copied(item) for item in value)
    if isinstance(value, BaseOperator):
        return copied(compile_node(value))
    return value
