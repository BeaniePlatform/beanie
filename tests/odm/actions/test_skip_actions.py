"""`skip_actions` lists directions (`Before`, `After`) and hook names to skip on
the owner of a write; `skip_actions_on` skips every hook of the owner or of
the owner and its links. The skip goes by name only (a position is a
`TypeError` before any hook runs), it reaches the ValidateOnSave hooks of the
call, and a write that is queued on a bulk writer takes it too: the owner's
before hooks are skipped at queueing, its after hooks at `commit()`."""

import inspect
from typing import Any

import pytest

from beanie import Document
from beanie.actions import (
    After,
    Before,
    Insert,
    Save,
    SkipActionsOn,
    ValidateOnSave,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

LOG: list[str] = []


class Entry(Document):
    n: int = 0

    @before_event(ValidateOnSave)
    def before_validate(self):
        LOG.append("before validate")

    @before_event(Save)
    def before_save(self):
        LOG.append("before save")

    @after_event(Save)
    def after_save(self):
        LOG.append("after save")


class Noted(Document):
    text: str = ""

    @before_event(Insert)
    def note_before(self):
        LOG.append("before")

    @after_event(Insert)
    def note_after(self):
        LOG.append("after")


class Cover(Document):
    text: str = ""

    @before_event(Insert)
    def cover_before(self):
        LOG.append("cover before")

    @after_event(Insert)
    def cover_after(self):
        LOG.append("cover after")


class Booklet(Document):
    text: str = ""
    cover: Link[Cover] | None = None

    @before_event(Insert)
    def booklet_before(self):
        LOG.append("booklet before")

    @after_event(Insert)
    def booklet_after(self):
        LOG.append("booklet after")


@pytest.fixture
async def ready():
    async with init(Entry, Noted, Cover, Booklet):
        LOG.clear()
        yield


async def test_a_list_of_directions_and_hook_names_is_accepted(ready):
    await Noted(text="a").insert(skip_actions=[Before])
    assert LOG == ["after"]
    LOG.clear()
    await Noted(text="b").insert(skip_actions=["note_before", After])
    assert LOG == []
    await Noted(text="c").insert(skip_actions=[])
    assert LOG == ["before", "after"]


@pytest.mark.parametrize("collection", [tuple, set, frozenset])
async def test_a_tuple_a_set_and_a_frozenset_of_names_are_accepted(
    ready, collection
):
    await Noted(text="a").insert(skip_actions=collection([Before]))
    assert LOG == ["after"]
    LOG.clear()
    await Noted(text="b").insert(skip_actions=collection(["note_after"]))
    assert LOG == ["before"]


async def test_a_skip_list_by_name_skips_that_direction(ready):
    await Entry(n=1).save(skip_actions=[Before])
    assert LOG == ["after save"]


async def test_a_hook_name_skips_that_hook_and_leaves_the_validate_hook(ready):
    await Entry(n=1).save(skip_actions=["before_save"])
    assert LOG == ["before validate", "after save"]


SKIPPING_WRITES = [
    "insert",
    "insert_one",
    "create",
    "insert_many",
    "save",
    "replace",
    "replace_many",
    "save_changes",
    "delete",
    "restore",
    "set",
    "inc",
    "current_date",
    "update",
    "validate_self",
]


@pytest.mark.parametrize("name", SKIPPING_WRITES)
def test_every_write_takes_the_skip_parameters_by_keyword_only(name):
    parameters = inspect.signature(getattr(Entry, name)).parameters
    for parameter in ("skip_actions", "skip_actions_on"):
        assert parameters[parameter].kind is inspect.Parameter.KEYWORD_ONLY


async def test_a_position_fails_before_any_hook(ready):
    save: Any = Entry(n=1).save
    with pytest.raises(TypeError):
        await save(None, WriteRules.DO_NOTHING, False, None)
    assert LOG == []
    assert await Entry.count() == 0


# ---------------------------------------------------------- bulk writer


async def test_a_wrong_skip_actions_on_is_refused_and_nothing_is_queued(
    ready,
):
    writer = BulkWriter()
    with pytest.raises(QueryError, match="skip_actions_on"):
        await Noted.insert_one(
            Noted(text="x"), bulk_writer=writer, skip_actions_on="bogus"
        )
    assert len(writer.operations) == 0
    assert LOG == []


async def test_owner_and_links_with_a_list_is_refused_on_a_writer(ready):
    writer = BulkWriter()
    with pytest.raises(QueryError):
        await Noted.insert_one(
            Noted(text="x"),
            bulk_writer=writer,
            skip_actions=[Before],
            skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
        )
    assert len(writer.operations) == 0
    assert LOG == []


@pytest.mark.parametrize(
    "mode, ran",
    [
        (SkipActionsOn.OWNER, ["cover before", "cover after"]),
        (SkipActionsOn.OWNER_AND_LINKS, []),
    ],
)
async def test_a_queued_insert_with_links_takes_the_skip_mode(
    ready, mode, ran
):
    writer = BulkWriter()
    await Booklet.insert_one(
        Booklet(text="x", cover=Cover(text="c")),
        bulk_writer=writer,
        link_rule=WriteRules.WRITE,
        skip_actions_on=mode,
    )
    await writer.commit()
    assert ran == LOG
    assert await Booklet.count() == 1
    assert await Cover.count() == 1


async def test_skip_before_on_a_writer_skips_the_before_hook_of_the_owner(
    ready,
):
    writer = BulkWriter()
    await Noted.insert_one(
        Noted(text="x"), bulk_writer=writer, skip_actions=[Before]
    )
    assert LOG == []
    assert len(writer.operations) == 1
    await writer.commit()
    assert LOG == ["after"]


async def test_a_hook_named_in_the_list_is_skipped_on_a_writer(ready):
    writer = BulkWriter()
    await Noted.insert_one(
        Noted(text="x"), bulk_writer=writer, skip_actions=["note_after"]
    )
    await writer.commit()
    assert LOG == ["before"]


@pytest.mark.parametrize(
    "level", [SkipActionsOn.OWNER, SkipActionsOn.OWNER_AND_LINKS]
)
async def test_skip_actions_on_skips_every_hook_of_the_owner_on_a_writer(
    ready, level
):
    writer = BulkWriter()
    noted = Noted(text="x")
    await Noted.insert_one(noted, bulk_writer=writer, skip_actions_on=level)
    assert LOG == []
    # the id is set and the row is queued
    assert noted.id is not None
    assert len(writer.operations) == 1
    await writer.commit()
    assert await Noted.get(noted.id) is not None
    assert LOG == []
