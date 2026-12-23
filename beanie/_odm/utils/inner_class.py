from typing import Any


def inner_class_owner(cls: type, name: str) -> type | None:
    """The class in the MRO of `cls` that declares the inner class `name`,
    or None. As `inner_class`, a field of that name does not count."""
    for base in cls.__mro__:
        if isinstance(base.__dict__.get(name), type):
            return base
    return None


def inner_class(cls: type, name: str) -> type | None:
    """The class that `cls` (or a base of it) declares under `name`, or None.

    A read through `getattr(cls, name)` also finds a field of that name:
    init puts an `FieldRef` on the class for every field, so a field
    named `Collection` or `Settings` looked like the inner class. Only a
    class counts here.
    """
    owner = inner_class_owner(cls, name)
    return None if owner is None else owner.__dict__[name]


def own_inner_class(cls: type, name: str) -> type | None:
    """The class that `cls` itself (not a base) declares under `name`, or
    None. As `inner_class`, a field of that name does not count."""
    found: Any = cls.__dict__.get(name)
    return found if isinstance(found, type) else None
