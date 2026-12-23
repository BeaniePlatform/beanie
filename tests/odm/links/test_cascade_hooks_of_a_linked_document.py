"""What the hooks of a linked document do in a cascade: the validate hooks of
the linked document run first, then its Insert, Save or Replace before hooks
once, then its after hooks. The linked document is written first and the
owner second; the owner's before hooks run once and the write of the owner
does not run them again."""

import pytest

from beanie import Document
from beanie.actions import (
    Insert,
    Replace,
    Save,
    SkipActionsOn,
    ValidateOnSave,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

LOG: list[str] = []


class Leaf(Document):
    n: int = 0

    @before_event(ValidateOnSave)
    def leaf_validate(self):
        LOG.append("leaf validate")

    @before_event(Insert)
    def leaf_before_insert(self):
        LOG.append("leaf before insert")

    @after_event(Insert)
    def leaf_after_insert(self):
        LOG.append("leaf after insert")

    @before_event(Save)
    def leaf_before_save(self):
        LOG.append("leaf before save")

    @before_event(Replace)
    def leaf_before_replace(self):
        LOG.append("leaf before replace")


class Trunk(Document):
    leaf: Link[Leaf]


class Lock(Document):
    n: int = 0

    @before_event(Insert)
    def lock_before(self):
        LOG.append("lock before insert")

    @after_event(Insert)
    def lock_after(self):
        LOG.append("lock after insert")


class Door(Document):
    lock: Link[Lock]

    @before_event(Insert)
    def door_before(self):
        LOG.append("door before insert")

    @after_event(Insert)
    def door_after(self):
        LOG.append("door after insert")


@pytest.fixture
async def database():
    LOG.clear()
    async with init(Leaf, Trunk) as database:
        yield database
    LOG.clear()


@pytest.fixture
async def door_database():
    LOG.clear()
    async with init(Lock, Door) as database:
        yield database
    LOG.clear()


async def test_a_cascaded_insert_runs_each_hook_of_the_link_once_validate_first(
    database,
):
    await Trunk(leaf=Leaf(n=1)).insert(link_rule=WriteRules.WRITE)
    assert LOG == [
        "leaf validate",
        "leaf before insert",
        "leaf after insert",
    ]


async def test_a_cascaded_save_and_replace_run_the_before_hook_once_validate_first(
    database,
):
    trunk = await Trunk(leaf=Leaf(n=1)).insert(link_rule=WriteRules.WRITE)
    LOG.clear()
    await trunk.save(link_rule=WriteRules.WRITE)
    assert LOG == ["leaf validate", "leaf before save"]
    LOG.clear()
    await trunk.replace(link_rule=WriteRules.WRITE)
    assert LOG == ["leaf validate", "leaf before replace"]


async def test_skipping_on_owner_and_links_runs_no_hook_of_the_link(database):
    await Trunk(leaf=Leaf(n=1)).insert(
        link_rule=WriteRules.WRITE,
        skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
    )
    assert LOG == []


async def test_a_cascade_on_a_writer_runs_each_hook_of_the_link_once_validate_first(
    database,
):
    async with BulkWriter() as writer:
        await Trunk.insert_one(
            Trunk(leaf=Leaf(n=1)),
            bulk_writer=writer,
            link_rule=WriteRules.WRITE,
        )
    assert LOG == [
        "leaf validate",
        "leaf before insert",
        "leaf after insert",
    ]


async def test_a_save_and_a_replace_on_a_writer_run_the_before_hook_once(
    database,
):
    trunk = await Trunk(leaf=Leaf(n=1)).insert(link_rule=WriteRules.WRITE)
    LOG.clear()
    async with BulkWriter() as writer:
        await trunk.save(link_rule=WriteRules.WRITE, bulk_writer=writer)
        await trunk.replace(link_rule=WriteRules.WRITE, bulk_writer=writer)
    assert LOG == [
        "leaf validate",
        "leaf before save",
        "leaf validate",
        "leaf before replace",
    ]


async def test_a_cascading_insert_writes_the_link_first_and_runs_each_hook_once(
    door_database,
):
    await Door(lock=Lock(n=1)).insert(link_rule=WriteRules.WRITE)
    assert LOG == [
        "door before insert",
        "lock before insert",
        "lock after insert",
        "door after insert",
    ]
