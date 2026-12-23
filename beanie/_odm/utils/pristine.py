"""
Fields of a Document subclass that was made after `init_beanie`.

`init_beanie` puts an `FieldRef` on a class for each of its fields
(`Model.price > 3` works because of it) and does the same for the Document
parents of the class. Pydantic reads the class attributes of the parents when
it collects the fields of a new subclass, and takes those expressions as the
defaults of the fields it inherits. `repair_inherited_defaults` runs when the
subclass is complete, gives such a field its real default back (the one of the
parent, or none when the class declares the field without a default) and
rebuilds the class. A class made before `init_beanie` is never touched.
"""

from __future__ import annotations

import inspect
from copy import copy
from typing import Any

from pydantic_core import PydanticUndefined

from beanie._odm.fields import FieldRef


def _parent_field(cls: type[Any], name: str) -> Any:
    for base in cls.__mro__[1:]:
        fields = getattr(base, "model_fields", None)
        if fields and name in fields:
            found = fields[name]
            if not isinstance(found.default, FieldRef):
                return found
    return None


def repair_inherited_defaults(cls: type[Any]) -> None:
    fields = cls.model_fields
    broken = [
        name
        for name, info in fields.items()
        if isinstance(info.default, FieldRef)
    ]
    if not broken:
        return
    own = inspect.get_annotations(cls)
    for name in broken:
        inherited = None if name in own else _parent_field(cls, name)
        if inherited is not None:
            fields[name] = copy(inherited)
        else:
            fixed = copy(fields[name])
            fixed.default = PydanticUndefined
            fields[name] = fixed
    cls.model_rebuild(force=True, raise_errors=False)
