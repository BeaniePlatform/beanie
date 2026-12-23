"""Every write that runs hooks takes `skip_actions` and `skip_actions_on`, and
the choice reaches every hook the write runs: a save runs ValidateOnSave and
Save, `save_changes` ValidateOnSave and SaveChanges, `set`, `inc`, `update` and
`current_date` run Update. `skip_actions_on=SkipActionsOn.OWNER` skips every
hook, `skip_actions=[Before]` every before hook, `skip_actions=[After]` every
after hook, the name of one hook that hook. Without a skip every hook runs.
`skip_actions` and `skip_actions_on` never go together."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from inspect import isawaitable
from typing import Any

import pytest

from beanie import Document
from beanie.actions import (
    After,
    Before,
    Delete,
    Insert,
    Replace,
    Restore,
    Save,
    SaveChanges,
    SkipActionsOn,
    Update,
    ValidateOnSave,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.contract

LOG: list[str] = []


class Tracked(Document):
    name: str = ""
    hits: int = 0
    stamp: datetime | None = None

    @before_event(ValidateOnSave)
    def pre_validate(self) -> None:
        LOG.append("pre:V")

    @after_event(ValidateOnSave)
    def post_validate(self) -> None:
        LOG.append("post:V")

    @before_event(Insert)
    def pre_insert(self) -> None:
        LOG.append("pre:I")

    @after_event(Insert)
    def post_insert(self) -> None:
        LOG.append("post:I")

    @before_event(Replace)
    def pre_replace(self) -> None:
        LOG.append("pre:R")

    @after_event(Replace)
    def post_replace(self) -> None:
        LOG.append("post:R")

    @before_event(Save)
    def pre_save(self) -> None:
        LOG.append("pre:S")

    @after_event(Save)
    def post_save(self) -> None:
        LOG.append("post:S")

    @before_event(SaveChanges)
    def pre_save_changes(self) -> None:
        LOG.append("pre:SC")

    @after_event(SaveChanges)
    def post_save_changes(self) -> None:
        LOG.append("post:SC")

    @before_event(Update)
    def pre_update(self) -> None:
        LOG.append("pre:U")

    @after_event(Update)
    def post_update(self) -> None:
        LOG.append("post:U")

    @before_event(Delete)
    def pre_delete(self) -> None:
        LOG.append("pre:D")

    @after_event(Delete)
    def post_delete(self) -> None:
        LOG.append("post:D")

    @before_event(Restore)
    def pre_restore(self) -> None:
        LOG.append("pre:RS")

    @after_event(Restore)
    def post_restore(self) -> None:
        LOG.append("post:RS")

    class Settings:
        use_state_management = True
        use_soft_delete = True


Skip = dict[str, Any]


@dataclass(frozen=True)
class Write:
    """One write: how its document is made, the call, the hooks it runs in
    order, and the name of its before hook (what a skip by name takes out)."""

    make: Callable[[], Awaitable[Tracked] | Tracked]
    call: Callable[[Tracked, Skip], Awaitable[Any]]
    log: list[str]
    before_hook: str


async def stored() -> Tracked:
    return await Tracked(name="a").insert()


async def marked() -> Tracked:
    document = await Tracked(name="a").insert()
    await document.delete()
    return document


def new() -> Tracked:
    return Tracked(name="a")


async def changed() -> Tracked:
    document = await Tracked(name="a").insert()
    document.name = "changed"
    return document


async def _insert(document: Tracked, skip: Skip) -> Any:
    return await document.insert(**skip)


async def _create(document: Tracked, skip: Skip) -> Any:
    return await document.create(**skip)


async def _insert_one(document: Tracked, skip: Skip) -> Any:
    return await Tracked.insert_one(document, **skip)


async def _insert_many(document: Tracked, skip: Skip) -> Any:
    return await Tracked.insert_many([document], **skip)


async def _replace(document: Tracked, skip: Skip) -> Any:
    return await document.replace(**skip)


async def _replace_many(document: Tracked, skip: Skip) -> Any:
    return await Tracked.replace_many([document], **skip)


async def _validate_self(document: Tracked, skip: Skip) -> Any:
    return await document.validate_self(**skip)


async def _save(document: Tracked, skip: Skip) -> Any:
    return await document.save(**skip)


async def _save_changes(document: Tracked, skip: Skip) -> Any:
    return await document.save_changes(**skip)


async def _update(document: Tracked, skip: Skip) -> Any:
    return await document.update({"$set": {"name": "other"}}, **skip)


async def _set(document: Tracked, skip: Skip) -> Any:
    return await document.set({"name": "other"}, **skip)


async def _inc(document: Tracked, skip: Skip) -> Any:
    return await document.inc({"hits": 1}, **skip)


async def _current_date(document: Tracked, skip: Skip) -> Any:
    return await document.current_date({"stamp": True}, **skip)


async def _delete(document: Tracked, skip: Skip) -> Any:
    return await document.delete(**skip)


async def _hard_delete(document: Tracked, skip: Skip) -> Any:
    return await document.delete(hard=True, **skip)


async def _restore(document: Tracked, skip: Skip) -> Any:
    return await document.restore(**skip)


INSERTED = ["pre:V", "post:V", "pre:I", "post:I"]
REPLACED = ["pre:V", "post:V", "pre:R", "post:R"]
UPDATED = ["pre:U", "post:U"]
DELETED = ["pre:D", "post:D"]

WRITES = {
    "insert": Write(new, _insert, INSERTED, "pre_insert"),
    "create": Write(new, _create, INSERTED, "pre_insert"),
    "insert_one": Write(new, _insert_one, INSERTED, "pre_insert"),
    "insert_many": Write(new, _insert_many, INSERTED, "pre_insert"),
    "validate_self": Write(
        new, _validate_self, ["pre:V", "post:V"], "pre_validate"
    ),
    "replace": Write(stored, _replace, REPLACED, "pre_replace"),
    "replace_many": Write(stored, _replace_many, REPLACED, "pre_replace"),
    "save": Write(
        changed, _save, ["pre:V", "post:V", "pre:S", "post:S"], "pre_save"
    ),
    "save_changes": Write(
        changed,
        _save_changes,
        ["pre:V", "post:V", "pre:SC", "post:SC"],
        "pre_save_changes",
    ),
    "update": Write(stored, _update, UPDATED, "pre_update"),
    "set": Write(stored, _set, UPDATED, "pre_update"),
    "inc": Write(stored, _inc, UPDATED, "pre_update"),
    "current_date": Write(stored, _current_date, UPDATED, "pre_update"),
    "soft delete": Write(stored, _delete, DELETED, "pre_delete"),
    "hard delete": Write(stored, _hard_delete, DELETED, "pre_delete"),
    "restore": Write(marked, _restore, ["pre:RS", "post:RS"], "pre_restore"),
}


@pytest.fixture
async def ready():
    async with init(Tracked):
        yield


async def made(write: Write) -> Tracked:
    document = write.make()
    if isawaitable(document):
        document = await document
    return document


async def run(name: str, **skip: Any) -> list[str]:
    write = WRITES[name]
    document = await made(write)
    LOG.clear()
    await write.call(document, skip)
    return list(LOG)


@pytest.mark.parametrize("name", WRITES)
async def test_without_a_skip_every_hook_runs(ready, name):
    assert await run(name) == WRITES[name].log


@pytest.mark.parametrize("name", WRITES)
async def test_skip_owner_runs_no_hook(ready, name):
    assert await run(name, skip_actions_on=SkipActionsOn.OWNER) == []


@pytest.mark.parametrize("name", WRITES)
async def test_skip_owner_and_links_runs_no_hook(ready, name):
    log = await run(name, skip_actions_on=SkipActionsOn.OWNER_AND_LINKS)
    assert log == []


@pytest.mark.parametrize("name", WRITES)
@pytest.mark.parametrize("direction", [Before, "BEFORE"])
async def test_skip_before_runs_only_the_after_hooks(ready, name, direction):
    expected = [entry for entry in WRITES[name].log if entry[:4] != "pre:"]
    assert await run(name, skip_actions=[direction]) == expected
    assert expected != []


@pytest.mark.parametrize("name", WRITES)
@pytest.mark.parametrize("direction", [After, "AFTER"])
async def test_skip_after_runs_only_the_before_hooks(ready, name, direction):
    expected = [entry for entry in WRITES[name].log if entry[:5] != "post:"]
    assert await run(name, skip_actions=[direction]) == expected
    assert expected != []


@pytest.mark.parametrize("name", WRITES)
async def test_skip_by_hook_name_skips_that_hook_only(ready, name):
    write = WRITES[name]
    skipped = {
        "pre_insert": "pre:I",
        "pre_validate": "pre:V",
        "pre_replace": "pre:R",
        "pre_save": "pre:S",
        "pre_save_changes": "pre:SC",
        "pre_update": "pre:U",
        "pre_delete": "pre:D",
        "pre_restore": "pre:RS",
    }[write.before_hook]
    expected = [entry for entry in write.log if entry != skipped]
    assert await run(name, skip_actions=[write.before_hook]) == expected
    assert skipped in write.log


@pytest.mark.parametrize("name", WRITES)
async def test_an_empty_list_skips_nothing(ready, name):
    assert await run(name, skip_actions=[]) == WRITES[name].log


@pytest.mark.parametrize("name", WRITES)
async def test_the_two_parameters_together_are_refused_before_any_hook(
    ready, name
):
    write = WRITES[name]
    document = await made(write)
    LOG.clear()
    with pytest.raises(QueryError, match="use one"):
        await write.call(
            document,
            {"skip_actions": [Before], "skip_actions_on": SkipActionsOn.OWNER},
        )
    assert LOG == []
    if write.make is new:
        assert await Tracked.count() == 0


WRONG_MODE_HINT = "Pass SkipActionsOn.OWNER or SkipActionsOn.OWNER_AND_LINKS."


def text_of(bad: Any) -> str:
    return (
        "skip_actions_on must be SkipActionsOn.OWNER or "
        f"SkipActionsOn.OWNER_AND_LINKS, got {bad!r}"
    )


async def row_of(document: Tracked) -> dict[str, Any] | None:
    return await Tracked.get_pymongo_collection().find_one(
        {"_id": document.id}
    )


@pytest.mark.parametrize("name", WRITES)
@pytest.mark.parametrize(
    "bad", ["OWNER", "OWNER_AND_LINKS", "owner", "NOPE", 3]
)
async def test_a_string_or_a_wrong_type_of_skip_actions_on_is_refused(
    ready, name, bad
):
    write = WRITES[name]
    document = await made(write)
    before = await row_of(document)
    LOG.clear()
    with pytest.raises(QueryError) as caught:
        await write.call(document, {"skip_actions_on": bad})
    assert str(caught.value) == text_of(bad)
    assert caught.value.beanie_hint == WRONG_MODE_HINT
    assert LOG == []
    assert await row_of(document) == before
    if write.make is new:
        assert await Tracked.count() == 0


@pytest.mark.parametrize("bad", ["OWNER", "OWNER_AND_LINKS", "NOPE"])
async def test_a_wrong_skip_actions_on_is_refused_before_a_write_is_queued(
    ready, bad
):
    stored_document = await stored()
    before = await row_of(stored_document)
    stored_document.name = "changed"
    writer = BulkWriter()
    LOG.clear()
    with pytest.raises(QueryError) as caught:
        await Tracked.insert_one(
            new(), bulk_writer=writer, skip_actions_on=bad
        )
    assert str(caught.value) == text_of(bad)
    assert caught.value.beanie_hint == WRONG_MODE_HINT
    with pytest.raises(QueryError) as caught:
        await stored_document.replace(bulk_writer=writer, skip_actions_on=bad)
    assert str(caught.value) == text_of(bad)
    assert caught.value.beanie_hint == WRONG_MODE_HINT
    assert len(writer.operations) == 0
    assert LOG == []
    assert await Tracked.count() == 1
    assert await row_of(stored_document) == before


HOOKS_OF_TRACKED = (
    "post_delete, post_insert, post_replace, post_restore, post_save, "
    "post_save_changes, post_update, post_validate, pre_delete, pre_insert, "
    "pre_replace, pre_restore, pre_save, pre_save_changes, pre_update, "
    "pre_validate"
)
NAME_HINT = (
    f"Pass Before, After or the name of a hook of Tracked: {HOOKS_OF_TRACKED}."
)


def name_text(item: Any) -> str:
    return (
        f"skip_actions names {item!r}, which is neither a direction nor a "
        "hook of Tracked"
    )


@pytest.mark.parametrize("name", WRITES)
@pytest.mark.parametrize(
    "skip, item",
    [
        (["no_such_hook"], "no_such_hook"),
        (["before"], "before"),
        (["after"], "after"),
        (["pre_insert", "no_such_hook"], "no_such_hook"),
        (("no_such_hook",), "no_such_hook"),
        ({"no_such_hook"}, "no_such_hook"),
        (frozenset({"no_such_hook"}), "no_such_hook"),
    ],
)
async def test_a_name_that_is_no_direction_and_no_hook_is_refused(
    ready, name, skip, item
):
    write = WRITES[name]
    document = await made(write)
    before = await row_of(document)
    LOG.clear()
    with pytest.raises(QueryError) as caught:
        await write.call(document, {"skip_actions": skip})
    assert str(caught.value) == name_text(item)
    assert caught.value.beanie_hint == NAME_HINT
    assert LOG == []
    assert await row_of(document) == before
    if write.make is new:
        assert await Tracked.count() == 0


async def test_a_wrong_name_is_refused_before_a_write_is_queued(ready):
    stored_document = await stored()
    before = await row_of(stored_document)
    stored_document.name = "changed"
    writer = BulkWriter()
    LOG.clear()
    with pytest.raises(QueryError) as caught:
        await Tracked.insert_one(
            new(), bulk_writer=writer, skip_actions=["no_such_hook"]
        )
    assert str(caught.value) == name_text("no_such_hook")
    assert caught.value.beanie_hint == NAME_HINT
    with pytest.raises(QueryError) as caught:
        await stored_document.replace(
            bulk_writer=writer, skip_actions=["no_such_hook"]
        )
    assert str(caught.value) == name_text("no_such_hook")
    assert len(writer.operations) == 0
    assert LOG == []
    assert await Tracked.count() == 1
    assert await row_of(stored_document) == before
