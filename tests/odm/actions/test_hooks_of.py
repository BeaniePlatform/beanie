"""`ActionRegistry.hooks_of` reads the hooks of a class without running them:
name, docstring, direction and the events of each hook once."""

import dataclasses
import functools

import pytest

from beanie import Document
from beanie._odm.actions import ActionDirections, ActionRegistry, HookInfo
from beanie.actions import (
    After,
    Before,
    Insert,
    Save,
    after_event,
    before_event,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

RAN: list[str] = []


class Ledger(Document):
    n: int = 0

    @before_event(Insert, Save)
    def tidy(self) -> None:
        """Tidy before a write."""
        RAN.append("tidy")

    @after_event(Insert)
    def record(self) -> None:
        RAN.append("record")


async def test_each_hook_is_listed_once_with_its_events() -> None:
    async with init(Ledger):
        hooks = {h.name: h for h in ActionRegistry.hooks_of(Ledger)}
    assert set(hooks) == {"tidy", "record"}
    assert hooks["tidy"].direction == Before
    assert set(hooks["tidy"].events) == {Insert, Save}
    assert hooks["tidy"].doc == "Tidy before a write."
    assert hooks["record"].direction == After
    assert hooks["record"].doc is None
    assert RAN == []


async def test_a_hook_without_a_name_is_listed_unread() -> None:
    async with init(Ledger):
        ActionRegistry.add_action(
            Ledger,
            [Insert],
            ActionDirections.AFTER,
            functools.partial(print, "x"),
        )
        unread = [h for h in ActionRegistry.hooks_of(Ledger) if h.name is None]
        names = ActionRegistry.hook_names(Ledger)
    assert len(unread) == 1
    assert unread[0].doc is None
    assert names == ["record", "tidy"]


def test_a_class_without_hooks_has_none() -> None:
    class Bare(Document):
        n: int = 0

    assert ActionRegistry.hooks_of(Bare) == []


def test_a_hook_info_cannot_be_changed() -> None:
    info = HookInfo("x", ActionDirections.BEFORE, (Insert,), None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        info.__setattr__("name", "y")
