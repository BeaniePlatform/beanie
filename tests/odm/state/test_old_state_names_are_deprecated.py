"""The flat state names of 2.x on a document (`is_changed`, `has_changed`,
`get_changes()`, ...) still work and warn with the one text of the package,
pointing at the line of the caller. The new `beanie_state` calls never warn.
Every old name has a row in the one table of deprecations."""

import warnings
from collections.abc import Callable
from typing import Any

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.contract

TAIL = "It will be removed in a future release."


class Tracked(Document):
    name: str = ""

    class Settings:
        use_state_management = True
        state_management_save_previous = True


@pytest.fixture
async def tracked():
    async with init(Tracked):
        document = Tracked(name="a")
        await document.insert()
        document.name = "b"
        await document.save_changes()
        document.name = "c"
        yield document


def said(old: str, new: str) -> str:
    return f"{old} is deprecated, use {new}. {TAIL}"


def record(
    call: Callable[[], Any],
) -> tuple[Any, list[warnings.WarningMessage]]:
    """The result of `call` and the DeprecationWarnings it gave."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = call()
    return result, [
        w for w in caught if issubclass(w.category, DeprecationWarning)
    ]


# name, is a call, the new way, the result for a document that was inserted
# with the name "a", saved with "b" and has the name "c" now
STATE_METHODS = [
    ("is_changed", False, "Document.beanie_state.is_changed", True),
    ("has_changed", False, "Document.beanie_state.has_changed", True),
    (
        "get_changes",
        True,
        "Document.beanie_state.changes()",
        {"name": "c"},
    ),
    (
        "get_previous_changes",
        True,
        "Document.beanie_state.previous_changes()",
        {"name": "b"},
    ),
    ("rollback", True, "Document.beanie_state.rollback()", None),
    ("get_saved_state", True, "Document.beanie_state.saved_state", "b"),
    (
        "get_previous_saved_state",
        True,
        "Document.beanie_state.previous_saved_state",
        "a",
    ),
]


@pytest.mark.parametrize("name, is_call, new, given", STATE_METHODS)
def test_an_old_state_method_warns_and_still_works(
    tracked, name, is_call, new, given
):
    def use():
        value = getattr(tracked, name)
        return value() if is_call else value

    value, caught = record(use)
    shown = f"Document.{name}()" if is_call else f"Document.{name}"
    assert [str(w.message) for w in caught] == [said(shown, new)]
    assert caught[0].filename == __file__
    if name == "get_saved_state":
        assert value is not None
        assert value["name"] == "b"
    elif name == "get_previous_saved_state":
        assert value is not None
        assert value["name"] == given
    else:
        assert value == given


def test_the_new_state_calls_do_not_warn(tracked):
    state = tracked.beanie_state

    def use_every_call():
        state.is_changed
        state.has_changed
        state.has_pending_write
        state.previous_changes()
        state.saved_state
        state.previous_saved_state
        return state.changes()

    value, caught = record(use_every_call)
    assert value == {"name": "c"}
    assert caught == []
