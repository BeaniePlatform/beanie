"""Write an action: a method marked with `before_event` or `after_event` runs
around the write of its event, hooks are found when they are declared in the
class, in a base class, in a plain mixin, as sync or async functions, with a
list of events or several arguments, and also when their name starts with an
underscore. The hooks of an event run for every write that raises it."""

import pytest
from pydantic import PrivateAttr

from beanie import Document
from beanie.actions import (
    Delete,
    Insert,
    Replace,
    Save,
    SaveChanges,
    Update,
    ValidateOnSave,
    after_event,
    before_event,
)
from tests.support.database import init

pytestmark = pytest.mark.feature


class SyncHooks(Document):
    name: str
    _trace: list[str] = PrivateAttr(default_factory=list)

    class Settings:
        use_state_management = True
        validate_on_save = True

    @before_event(Insert)
    def before_insert(self):
        self._trace.append("before insert")

    @after_event(Insert)
    def after_insert(self):
        self._trace.append("after insert")

    @before_event(Replace)
    def before_replace(self):
        self._trace.append("before replace")

    @after_event(Replace)
    def after_replace(self):
        self._trace.append("after replace")

    @before_event(Save)
    def before_save(self):
        self._trace.append("before save")

    @after_event(Save)
    def after_save(self):
        self._trace.append("after save")

    @before_event(SaveChanges)
    def before_save_changes(self):
        self._trace.append("before save_changes")

    @after_event(SaveChanges)
    def after_save_changes(self):
        self._trace.append("after save_changes")

    @before_event(Delete)
    def before_delete(self):
        self._trace.append("before delete")

    @after_event(Delete)
    def after_delete(self):
        self._trace.append("after delete")

    @before_event(Update)
    def before_update(self):
        self._trace.append("before update")

    @after_event(Update)
    def after_update(self):
        self._trace.append("after update")

    @before_event(ValidateOnSave)
    def before_validate(self):
        self._trace.append("before validate_on_save")

    @after_event(ValidateOnSave)
    def after_validate(self):
        self._trace.append("after validate_on_save")


class AsyncHooks(Document):
    name: str
    _trace: list[str] = PrivateAttr(default_factory=list)

    class Settings:
        use_state_management = True

    @before_event(Insert)
    async def before_insert(self):
        self._trace.append("before insert")

    @after_event(Insert)
    async def after_insert(self):
        self._trace.append("after insert")

    @before_event(Replace)
    async def before_replace(self):
        self._trace.append("before replace")

    @after_event(Replace)
    async def after_replace(self):
        self._trace.append("after replace")

    @before_event(Save)
    async def before_save(self):
        self._trace.append("before save")

    @after_event(Save)
    async def after_save(self):
        self._trace.append("after save")

    @before_event(SaveChanges)
    async def before_save_changes(self):
        self._trace.append("before save_changes")

    @after_event(SaveChanges)
    async def after_save_changes(self):
        self._trace.append("after save_changes")

    @before_event(Delete)
    async def before_delete(self):
        self._trace.append("before delete")

    @after_event(Delete)
    async def after_delete(self):
        self._trace.append("after delete")

    @before_event(Update)
    async def before_update(self):
        self._trace.append("before update")

    @after_event(Update)
    async def after_update(self):
        self._trace.append("after update")


class InheritingHooks(SyncHooks):
    pass


class UnderscoreHooks(Document):
    """The same hooks, every name starts with an underscore."""

    name: str
    _trace: list[str] = PrivateAttr(default_factory=list)

    class Settings:
        use_state_management = True

    @before_event(Insert)
    def _before_insert(self):
        self._trace.append("before insert")

    @after_event(Insert)
    async def _after_insert(self):
        self._trace.append("after insert")

    @before_event(Replace)
    def _before_replace(self):
        self._trace.append("before replace")

    @after_event(Replace)
    async def _after_replace(self):
        self._trace.append("after replace")

    @before_event(Save)
    def _before_save(self):
        self._trace.append("before save")

    @after_event(Save)
    async def _after_save(self):
        self._trace.append("after save")

    @before_event(SaveChanges)
    def _before_save_changes(self):
        self._trace.append("before save_changes")

    @after_event(SaveChanges)
    async def _after_save_changes(self):
        self._trace.append("after save_changes")

    @before_event(Delete)
    def _before_delete(self):
        self._trace.append("before delete")

    @after_event(Delete)
    async def _after_delete(self):
        self._trace.append("after delete")

    @before_event(Update)
    def _before_update(self):
        self._trace.append("before update")

    @after_event(Update)
    async def _after_update(self):
        self._trace.append("after update")


class HookMixin:
    @before_event(Insert, Replace)
    def before_write(self):
        self._trace.append("before write")

    @after_event([Insert, Replace])
    async def after_write(self):
        self._trace.append("after write")


class MixinHooks(HookMixin, Document):
    name: str
    _trace: list[str] = PrivateAttr(default_factory=list)


class OneHookOnly(Document):
    name: str
    _trace: list[str] = PrivateAttr(default_factory=list)

    @before_event(Insert)
    def stamp(self):
        self._trace.append("stamped")


MODELS = [
    SyncHooks,
    AsyncHooks,
    InheritingHooks,
    UnderscoreHooks,
    MixinHooks,
    OneHookOnly,
]


@pytest.fixture
async def ready():
    async with init(*MODELS):
        yield


async def run(document, method):
    """Do one write and return what the hooks of this document recorded."""
    if method == "insert":
        await document.insert()
    else:
        await document.insert()
        document._trace.clear()
    if method == "replace":
        await document.replace()
    elif method == "save":
        await document.save()
    elif method == "save_changes":
        document.name = "changed"
        await document.save_changes()
    elif method == "delete":
        await document.delete()
    elif method == "update":
        await document.set({"name": "changed"})
    return list(document._trace)


@pytest.mark.parametrize(
    "model", [AsyncHooks, InheritingHooks, UnderscoreHooks]
)
@pytest.mark.parametrize(
    "method", ["insert", "replace", "save", "save_changes", "delete", "update"]
)
async def test_before_and_after_hooks_run_for_each_write(ready, model, method):
    trace = await run(model(name="first"), method)
    assert f"before {method}" in trace, trace
    assert f"after {method}" in trace, trace
    assert trace.index(f"before {method}") < trace.index(f"after {method}")


@pytest.mark.parametrize("model", [SyncHooks, InheritingHooks])
@pytest.mark.parametrize("method", ["insert", "replace", "save"])
async def test_validate_on_save_hooks_run_before_the_write(
    ready, model, method
):
    trace = await run(model(name="first"), method)
    assert "before validate_on_save" in trace, trace
    assert "after validate_on_save" in trace, trace


@pytest.mark.parametrize("method", ["insert", "replace"])
async def test_hooks_of_a_mixin_run_with_a_list_and_with_several_events(
    ready, method
):
    trace = await run(MixinHooks(name="first"), method)
    assert trace == ["before write", "after write"]


async def test_a_single_hook_declared_alone_still_runs(ready):
    document = OneHookOnly(name="first")
    await document.insert()
    assert document._trace == ["stamped"]


@pytest.mark.parametrize(
    "events",
    [
        [Insert, Save],
        (Insert, Save),
        {Insert, Save},
        frozenset({Insert, Save}),
    ],
    ids=["list", "tuple", "set", "frozenset"],
)
async def test_the_events_of_a_mark_are_a_list_a_tuple_or_a_set(events):
    class Listed(Document):
        name: str = ""
        _trace: list[str] = PrivateAttr(default_factory=list)

        @before_event(events)
        def stamp(self):
            self._trace.append("ran")

    async with init(Listed):
        listed = await Listed().insert()
        await listed.save()
        await listed.replace()
    assert listed._trace == ["ran", "ran"]
