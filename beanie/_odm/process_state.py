"""The one list of what the library keeps for the whole process between two
inits. A module that keeps such a state registers a function that forgets it,
next to the place where the state is defined:

    process_state.register("beanie/_odm/cache.py:_backends", _backends.clear)

`beanie.testing.reset()` calls `clear_all()` and nothing else. A scan in
tests/ci (`test_module_state_is_registered.py`) keeps the list complete:
a module-level container that is neither registered nor listed there with the
reason it needs no clearing fails the test."""

import logging
from collections.abc import Callable, Iterable

log = logging.getLogger("beanie.init")

_clears: dict[str, Callable[[], object]] = {}
_forgets: dict[str, Callable[[set[type]], object]] = {}


def register(
    name: str,
    clear: Callable[[], object],
    forget: Callable[[set[type]], object] | None = None,
) -> None:
    """Register `clear` under `name` ("path/of/module.py:name"). The same name
    twice keeps the last function (a module that is imported again).

    A state that is kept per class also gives `forget(classes)`, which drops
    what is kept for those classes only: `InitResult.close()` calls it for
    the classes of its result."""
    _clears[name] = clear
    if forget is None:
        _forgets.pop(name, None)
    else:
        _forgets[name] = forget


def unregister(name: str) -> None:
    """Take a name out (for a test that registers a probe)."""
    _clears.pop(name, None)
    _forgets.pop(name, None)


def registered() -> set[str]:
    """The names that `clear_all` clears."""
    return set(_clears)


def forgets() -> set[str]:
    """The names that `forget` reaches."""
    return set(_forgets)


def forget(classes: Iterable[type]) -> None:
    """Drop what every registered state keeps for `classes`."""
    gone = set(classes)
    if not gone:
        return
    for name, forget_classes in list(_forgets.items()):
        try:
            forget_classes(gone)
        except Exception as error:
            # one state that cannot forget must not leave the others, or the
            # clients that `InitResult.close()` closes after this, behind
            log.warning(
                "process state %s could not forget %d classes: %s",
                name,
                len(gone),
                type(error).__name__,
            )


def clear_all() -> None:
    """Forget every registered state."""
    for clear in list(_clears.values()):
        clear()
