"""The dict and the list of a frozen settings object: they cannot be changed,
and they are still a `dict` and a `list`, so a copy, a pickle and `model_dump`
work as before."""

from collections.abc import Iterable
from typing import Any, NoReturn

from beanie.exceptions import UsageError

_MESSAGE = (
    "the settings of a class are fixed when init_beanie has set it up: change "
    "the Settings class of the model and call init_beanie again"
)


def _refuse(*_: Any, **__: Any) -> NoReturn:
    # a UsageError is also a TypeError: code that caught the TypeError of a
    # write to a frozen container keeps working
    raise UsageError(
        _MESSAGE, hint="Change the Settings class and call init_beanie again."
    )


class FrozenDict(dict[Any, Any]):
    """A dict that refuses every change."""

    __setitem__ = _refuse
    __delitem__ = _refuse
    __ior__ = _refuse
    clear = _refuse
    pop = _refuse
    popitem = _refuse
    setdefault = _refuse
    update = _refuse

    def __reduce__(self) -> tuple[Any, ...]:
        return (FrozenDict, (dict(self),))

    def __deepcopy__(self, memo: dict[int, Any]) -> "FrozenDict":
        import copy

        return FrozenDict(copy.deepcopy(dict(self), memo))

    def __copy__(self) -> "FrozenDict":
        return FrozenDict(dict(self))


class FrozenList(list[Any]):
    """A list that refuses every change."""

    __setitem__ = _refuse
    __delitem__ = _refuse
    __iadd__ = _refuse
    __imul__ = _refuse
    append = _refuse
    clear = _refuse
    extend = _refuse
    insert = _refuse
    pop = _refuse
    remove = _refuse
    reverse = _refuse
    sort = _refuse

    def __reduce__(self) -> tuple[Any, ...]:
        return (_frozen_list, (list(self),))

    def __deepcopy__(self, memo: dict[int, Any]) -> "FrozenList":
        import copy

        return _frozen_list(copy.deepcopy(list(self), memo))

    def __copy__(self) -> "FrozenList":
        return _frozen_list(list(self))


def frozen(value: Any) -> Any:
    """`value` with every dict and list in it, to the full depth, replaced by a
    `FrozenDict` and a `FrozenList`. Anything else (a model, a number, a
    function) is kept as it is. The result is a new structure; `value` is not
    changed."""
    if isinstance(value, dict):
        return FrozenDict({key: frozen(item) for key, item in value.items()})
    if isinstance(value, list):
        return _frozen_list(frozen(item) for item in value)
    return value


def _frozen_list(items: Iterable[Any]) -> FrozenList:
    """Make a `FrozenList` (the class cannot be filled by `append`)."""
    frozen = FrozenList()
    list.extend(frozen, items)
    return frozen
