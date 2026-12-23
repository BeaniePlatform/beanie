"""Actions run one by one in declaration order, base class actions first, sync
and async ones in turn; `parallel=True` opts an async action into running
together with its parallel neighbours, and the group finishes before the next
action starts. An error of an async action reaches the caller."""

import asyncio

import pytest
from pydantic import PrivateAttr

from beanie import Document
from beanie.actions import Insert, after_event, before_event
from tests.support.database import init

pytestmark = pytest.mark.feature


class Declared(Document):
    log: list[str] = []

    @before_event(Insert)
    async def zeta(self) -> None:
        await asyncio.sleep(0.05)
        self.log.append("zeta")

    @before_event(Insert)
    def alpha(self) -> None:
        self.log.append("alpha")

    @before_event(Insert)
    async def mid(self) -> None:
        self.log.append("mid")

    @after_event(Insert)
    async def done(self) -> None:
        self.log.append("done")


class Parent(Document):
    log: list[str] = []

    @before_event(Insert)
    def zz_parent(self) -> None:
        self.log.append("parent")


class Child(Parent):
    @before_event(Insert)
    def aa_child(self) -> None:
        self.log.append("child")


class Parallel(Document):
    log: list[str] = []
    _a_waiting: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)
    _b_done: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)

    @before_event(Insert, parallel=True)
    async def a(self) -> None:
        self._a_waiting.set()
        await asyncio.wait_for(self._b_done.wait(), timeout=2)
        self.log.append("a")

    @before_event(Insert, parallel=True)
    async def b(self) -> None:
        await asyncio.wait_for(self._a_waiting.wait(), timeout=2)
        self._b_done.set()
        self.log.append("b")

    @before_event(Insert)
    async def after_group(self) -> None:
        self.log.append("after_group")


class FailingGroup(Document):
    log: list[str] = []

    @before_event(Insert, parallel=True)
    async def fails_at_once(self) -> None:
        raise KeyError("group member failed")

    @before_event(Insert, parallel=True)
    async def finishes(self) -> None:
        await asyncio.sleep(0.05)
        self.log.append("finishes")

    @before_event(Insert)
    async def waits_for_the_group(self) -> None:
        self.log.append("after the group")


class Ordered(Document):
    log: list[str] = []

    @before_event(Insert)
    def sync_first(self) -> None:
        self.log.append("sync")

    @before_event(Insert)
    async def async_one(self) -> None:
        self.log.append("async")

    @after_event(Insert)
    async def after_one(self) -> None:
        self.log.append("after")


class Failing(Document):
    @before_event(Insert)
    async def boom(self) -> None:
        raise KeyError("hook failed")


class MultiFailBefore(Document):
    log: list[str] = []

    @before_event(Insert, parallel=True)
    async def slow_first(self) -> None:
        await asyncio.sleep(0.05)
        self.log.append("slow_first")
        raise ValueError("first failure")

    @before_event(Insert, parallel=True)
    async def fast_second(self) -> None:
        await asyncio.sleep(0.01)
        self.log.append("fast_second")
        raise KeyError("second failure")

    @before_event(Insert, parallel=True)
    async def third_also_fails(self) -> None:
        self.log.append("third")
        raise RuntimeError("third failure")

    @before_event(Insert)
    async def after_group(self) -> None:
        self.log.append("after_group")


class MultiFailAfter(Document):
    log: list[str] = []

    @after_event(Insert, parallel=True)
    async def first_after(self) -> None:
        await asyncio.sleep(0.03)
        self.log.append("first_after")
        raise ValueError("after first")

    @after_event(Insert, parallel=True)
    async def second_after(self) -> None:
        self.log.append("second_after")
        raise RuntimeError("after second")

    @after_event(Insert)
    async def trailing(self) -> None:
        self.log.append("trailing")


class CancellingGroup(Document):
    log: list[str] = []

    @before_event(Insert, parallel=True)
    async def ordinary_error(self) -> None:
        self.log.append("ordinary")
        raise ValueError("ordinary failure")

    @before_event(Insert, parallel=True)
    async def cancelled_member(self) -> None:
        await asyncio.sleep(0.02)
        self.log.append("cancelled")
        raise asyncio.CancelledError("member cancelled")

    @before_event(Insert, parallel=True)
    async def survivor(self) -> None:
        await asyncio.sleep(0.04)
        self.log.append("survivor")


async def test_actions_run_in_declaration_order():
    async with init(Declared):
        document = Declared()
        await document.insert()
    assert document.log == ["zeta", "alpha", "mid", "done"]


async def test_base_class_actions_come_first():
    async with init(Parent, Child):
        child = Child()
        await child.insert()
    assert child.log == ["parent", "child"]


async def test_the_order_of_sync_and_async_hooks_is_kept():
    async with init(Ordered):
        document = Ordered()
        await document.insert()
    assert document.log == ["sync", "async", "after"]


async def test_parallel_actions_run_together_and_before_the_next_one():
    async with init(Parallel):
        document = Parallel()
        # times out if a and b run one by one
        await document.insert()
    assert sorted(document.log[:2]) == ["a", "b"]
    assert document.log[2] == "after_group"


async def test_every_member_of_a_parallel_group_runs_when_one_fails():
    async with init(FailingGroup):
        document = FailingGroup()
        with pytest.raises(KeyError, match="group member failed"):
            await document.insert()
        # the other member finished, the hook after the group did not run
        assert document.log == ["finishes"]
        assert await FailingGroup.count() == 0


async def test_an_error_of_a_single_async_hook_reaches_the_caller():
    async with init(Failing):
        with pytest.raises(KeyError, match="hook failed"):
            await Failing().insert()
        assert await Failing.count() == 0


async def test_parallel_before_hooks_raise_first_and_attach_other_errors_as_notes():
    async with init(MultiFailBefore):
        document = MultiFailBefore()
        with pytest.raises(ValueError, match="first failure") as caught:
            await document.insert()
        notes = getattr(caught.value, "__notes__", [])
        assert notes == [
            "KeyError: KeyError('second failure')",
            "RuntimeError: RuntimeError('third failure')",
        ]
        assert set(document.log) == {"slow_first", "fast_second", "third"}
        assert "after_group" not in document.log
        assert await MultiFailBefore.count() == 0


async def test_parallel_after_hooks_raise_first_and_attach_other_errors_as_notes():
    async with init(MultiFailAfter):
        document = MultiFailAfter()
        with pytest.raises(ValueError, match="after first") as caught:
            await document.insert()
        notes = getattr(caught.value, "__notes__", [])
        assert notes == ["RuntimeError: RuntimeError('after second')"]
        assert set(document.log) == {"first_after", "second_after"}
        assert "trailing" not in document.log
        assert await MultiFailAfter.count() == 1


async def test_parallel_group_cancellation_beats_ordinary_error_and_keeps_it_as_note():
    async with init(CancellingGroup):
        document = CancellingGroup()
        with pytest.raises(asyncio.CancelledError) as caught:
            await document.insert()
        notes = getattr(caught.value, "__notes__", [])
        assert notes == ["ValueError: ValueError('ordinary failure')"]
        assert set(document.log) == {"ordinary", "cancelled", "survivor"}
        assert await CancellingGroup.count() == 0
