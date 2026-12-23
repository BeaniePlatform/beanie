"""The decorators that mark a function as a hook: `before_event`,
`after_event`, `register_action` and `before_field_change`. A mark that cannot
work is refused when the decorator is applied, with a hint (an event that is
not an `EventTypes` member, no event at all, `parallel=True` on a function that
is not async, a second mark on one function); a decorator only marks the
function and returns the same object."""

import asyncio
import inspect
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import PrivateAttr

import beanie.actions as actions
from beanie import Document
from beanie.actions import (
    After,
    Before,
    Delete,
    Insert,
    Save,
    after_event,
    before_event,
    before_field_change,
    register_action,
)
from beanie.exceptions import ModelError
from tests.support.database import init

pytestmark = pytest.mark.unit

calls: list[str] = []

NO_EVENT_TEXT = "a hook is marked with no event: it would never run"
NO_EVENT_HINT = (
    "Name the events, for example @before_event(Insert) or "
    "@after_event(Save, Update)."
)
NOT_AN_EVENT_HINT = (
    "Use one of the events, for example Insert, Replace, Save, Delete, Update."
)
NOT_ASYNC_HINT = "Make the hook `async def`, or drop parallel=True."
SECOND_MARK_HINT = (
    "Use a function for one hook only, and one mark decorator on it."
)
NOT_A_DIRECTION_HINT = (
    "Use Before or After, for example @before_event(Insert)."
)


def hook(self: Any) -> None:
    calls.append("ran")


def test_a_hook_with_no_event_is_refused_where_it_is_marked():
    with pytest.raises(ModelError) as caught:
        before_event()
    assert str(caught.value) == NO_EVENT_TEXT
    assert caught.value.beanie_hint == NO_EVENT_HINT
    assert caught.value.beanie_code == "model"


def test_an_empty_list_of_events_is_no_event_too():
    with pytest.raises(ModelError, match="no event"):
        after_event([])
    with pytest.raises(ModelError, match="no event"):
        register_action(([],), After)


@pytest.mark.parametrize(
    "make",
    [
        lambda: before_event(Insert, parallel=True),
        lambda: after_event(Insert, parallel=True),
        lambda: register_action((Insert,), Before, parallel=True),
    ],
    ids=["before_event", "after_event", "register_action"],
)
def test_parallel_on_a_function_that_is_not_async_is_refused(make):
    def sync_hook(self):
        pass

    with pytest.raises(ModelError) as caught:
        make()(sync_hook)
    assert "is marked parallel=True but is not an async function" in str(
        caught.value
    )
    assert caught.value.beanie_hint == NOT_ASYNC_HINT


def test_the_decorators_return_the_same_function_and_do_not_wrap_it():
    def first(self):
        """doc"""

    def second(self):
        pass

    def third(self):
        pass

    signature = inspect.signature(first)
    assert before_event(Insert)(first) is first
    assert after_event(Save)(second) is second
    assert register_action((Delete,), Before)(third) is third
    assert inspect.signature(first) == signature
    assert first.__doc__ == "doc"


def test_before_field_change_marks_the_function_and_returns_it():
    def watched(self):
        """doc"""

    signature = inspect.signature(watched)
    assert before_field_change("title")(watched) is watched
    assert inspect.signature(watched) == signature
    assert watched.__doc__ == "doc"


def test_an_event_that_is_not_one_names_every_event_in_the_text():
    text: Any = "INSERT"
    with pytest.raises(ModelError) as caught:
        before_event(text)
    assert str(caught.value) == (
        "'INSERT' is not an event; use one of the events of beanie "
        "(Insert, Replace, Save, SaveChanges, ValidateOnSave, Delete, "
        "Update, Restore) or a list of them, not a string"
    )
    assert caught.value.beanie_hint == NOT_AN_EVENT_HINT


@pytest.mark.parametrize(
    "bad",
    ["INSERT", "insert", "NOPE", "Insert", 5, {"a": 1}, None, 1.5, object()],
)
@pytest.mark.parametrize("decorator", [before_event, after_event])
def test_a_wrong_event_is_refused_when_the_decorator_is_applied(
    decorator, bad
):
    with pytest.raises(ModelError) as alone:
        decorator(bad)
    assert f"{bad!r} is not an event" in str(alone.value)
    assert alone.value.beanie_hint == NOT_AN_EVENT_HINT
    with pytest.raises(ModelError) as inside_a_list:
        decorator([Insert, bad])
    assert f"{bad!r} is not an event" in str(inside_a_list.value)


def test_register_action_refuses_the_string_of_an_event():
    with pytest.raises(ModelError) as caught:
        register_action(("NOPE",), Before)
    assert "'NOPE' is not an event" in str(caught.value)
    text: Any = "SAVE"
    with pytest.raises(ModelError, match="is not an event"):
        register_action(text, Before)


@pytest.mark.parametrize("bad", ["BEFORE", "AFTER", "before", 3, None])
def test_register_action_refuses_the_string_of_a_direction(bad):
    with pytest.raises(ModelError) as caught:
        register_action((Insert,), bad)
    assert f"{bad!r} is not a direction; use Before or After" in str(
        caught.value
    )
    assert caught.value.beanie_hint == NOT_A_DIRECTION_HINT


def test_register_action_takes_a_lone_event_as_one_event():
    marked = register_action(Save, Before)(hook)
    assert marked is hook


# ------------------------------------------------- a second mark is refused


def first_before(function):
    return before_event(Delete)(function)


def first_after(function):
    return after_event(Delete)(function)


def first_registered(function):
    return register_action((Delete,), After)(function)


def first_field_change(function):
    return before_field_change("n")(function)


MARKS: dict[str, Callable[[Callable[..., Any]], Callable[..., Any]]] = {
    "before_event": first_before,
    "after_event": first_after,
    "register_action": first_registered,
    "before_field_change": first_field_change,
}


@pytest.mark.parametrize("second", MARKS)
@pytest.mark.parametrize("first", MARKS)
async def test_a_second_mark_decorator_is_refused_and_the_hook_runs_once(
    first, second
):
    def marked_twice(self):
        calls.append("ran")

    marked = MARKS[first](marked_twice)
    with pytest.raises(ModelError) as caught:
        MARKS[second](marked)
    assert "is a hook already" in str(caught.value)
    assert caught.value.beanie_hint == SECOND_MARK_HINT

    class Note(Document):
        n: int = 0
        stamp = marked

        class Settings:
            use_state_management = True

    calls.clear()
    async with init(Note):
        note = await Note(n=1).insert()
        calls.clear()
        if first == "before_field_change":
            note.n = 2
            await note.save()
        else:
            await note.delete()
    assert calls == ["ran"]


def test_a_function_is_never_both_before_and_after():
    def one(self):
        pass

    before_event(Insert)(one)
    with pytest.raises(ModelError, match="is a hook already"):
        after_event(Save)(one)


# --------------------------------------------- register_action is public


def test_register_action_is_public_in_beanie_actions():
    assert "register_action" in actions.__all__
    assert actions.register_action.__module__ == "beanie.actions"


class Order(Document):
    n: int = 0

    @register_action((Insert, Save), After)
    async def notify(self) -> None:
        calls.append(f"after {self.n}")


async def test_a_hook_marked_by_register_action_runs_on_each_of_its_events():
    async with init(Order):
        calls.clear()
        order = await Order(n=1).insert()
        assert calls == ["after 1"]
        order.n = 2
        await order.save()
        assert calls == ["after 1", "after 2"]
        await order.replace()
        assert calls == ["after 1", "after 2"]


def test_parallel_is_a_keyword_argument_of_register_action():
    def sync_hook(self):
        pass

    positional: Any = register_action
    with pytest.raises(TypeError):
        positional((Insert,), After, True)(sync_hook)


async def test_parallel_by_keyword_marks_a_hook_that_runs_with_its_neighbours():
    class Gate(Document):
        n: int = 0
        _released: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)

        @register_action((Insert,), Before, parallel=True)
        async def first(self) -> None:
            calls.append("first waits")
            await asyncio.wait_for(self._released.wait(), timeout=2)
            calls.append("first done")

        @register_action((Insert,), Before, parallel=True)
        async def second(self) -> None:
            calls.append("second releases")
            self._released.set()

    async with init(Gate):
        calls.clear()
        await Gate().insert()
    assert sorted(calls[:2]) == ["first waits", "second releases"]
    assert calls[2] == "first done"
