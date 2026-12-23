"""The old names of settings and the names that replace them.

One table for every place that reads a setting a class declares: the setup
of a class (`init_settings`), the check of the settings of a family, and the
introspection of models that were not set up. An old name works and gives a
deprecation warning that points to the new name, once for each class and
name (the text is `beanie._deprecation`'s)."""

import weakref
from collections.abc import Callable, Iterable
from typing import Any

from beanie._deprecation import warn_deprecated

RENAMED_SETTINGS: dict[str, str] = {
    "class_id": "class_key",
    "class_id_value": "class_value",
}

# The old names that each class was told about.
_told: "weakref.WeakKeyDictionary[type, set[str]]" = (
    weakref.WeakKeyDictionary()
)


def old_name_of(new_name: str) -> str | None:
    """The old name of a setting, if it was renamed."""
    for old, new in RENAMED_SETTINGS.items():
        if new == new_name:
            return old
    return None


def warn_old_names(
    owner: type, old_names: Iterable[str], stacklevel: int = 3
) -> None:
    """Tell, once for `owner` and each name, that `old_names` are old names
    of settings."""
    told = _told.setdefault(owner, set())
    for old in old_names:
        if old not in RENAMED_SETTINGS or old in told:
            continue
        told.add(old)
        warn_deprecated(
            f"{owner.__name__}.Settings.{old}",
            f"{owner.__name__}.Settings.{RENAMED_SETTINGS[old]}",
            stacklevel=stacklevel,
        )


def read_setting(
    owner: type, new_name: str, read: Callable[[str], Any]
) -> Any:
    """A setting under its new name, else under its old name (which warns).
    `read` takes a name and gives the value, or None when it is not set."""
    value = read(new_name)
    if value is not None:
        return value
    old = old_name_of(new_name)
    if old is None:
        return value
    old_value = read(old)
    if old_value is not None:
        warn_old_names(owner, [old], stacklevel=4)
        return old_value
    return value
