"""Actions of linked documents in a cascade: a linked document runs its own
hooks once (the ValidateOnSave hook first), the after hook of an owner runs
after its back linked rows are written, a linked document that is not marked
deleted runs no Restore, and the same holds on a bulk writer."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import (
    Insert,
    Replace,
    Restore,
    Save,
    ValidateOnSave,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.fields import (
    BackLink,
    DeleteRules,
    Link,
    RestoreRules,
    WriteRules,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

LOG: list[str] = []
SEEN: list[tuple[str, int]] = []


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


class Folder(Document):
    name: str = ""

    @before_event(Restore)
    def before_restore(self):
        LOG.append(f"before Restore {self.name}")

    @after_event(Restore)
    def after_restore(self):
        LOG.append(f"after Restore {self.name}")

    class Settings:
        use_soft_delete = True


class Archive(Document):
    name: str = ""
    folder: Link[Folder] | None = None

    @before_event(Restore)
    def before_restore(self):
        LOG.append(f"before Restore {self.name}")

    @after_event(Restore)
    def after_restore(self):
        LOG.append(f"after Restore {self.name}")

    class Settings:
        use_soft_delete = True


class Squad(Document):
    motto: str
    cadets: list[BackLink["Cadet"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "squad"}
    )

    @after_event(Insert)
    async def count_cadets_written(self):
        written = await Cadet.get_pymongo_collection().count_documents(
            {"squad.$id": self.id}
        )
        SEEN.append((self.motto, written))


class Cadet(Document):
    callsign: str
    squad: Link[Squad] | None = None


@pytest.fixture
async def linked():
    async with init(Leaf, Trunk):
        LOG.clear()
        yield


@pytest.fixture
async def archived():
    async with init(Folder, Archive):
        LOG.clear()
        yield


@pytest.fixture
async def squads():
    async with init(Cadet, Squad):
        SEEN.clear()
        yield


# A linked document of a cascade: its validate hooks run first (in the plan,
# as for a direct write), then its Insert/Save/Replace before hooks once,
# then its after hooks.


async def test_a_cascaded_save_and_replace_run_the_before_hook_once_validate_hook_first(
    linked,
):
    trunk = await Trunk(leaf=Leaf(n=1)).insert(link_rule=WriteRules.WRITE)
    LOG.clear()
    await trunk.save(link_rule=WriteRules.WRITE)
    assert LOG == ["leaf validate", "leaf before save"]
    LOG.clear()
    await trunk.replace(link_rule=WriteRules.WRITE)
    assert LOG == ["leaf validate", "leaf before replace"]


async def test_a_save_and_a_replace_on_a_writer_run_the_before_hook_once(
    linked,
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


async def test_a_linked_document_that_is_not_marked_runs_no_restore(archived):
    folder = await Folder(name="c").insert()
    archive = await Archive(name="p", folder=folder).insert()
    archive = await Archive.get(archive.id, fetch_links=True)
    await archive.delete()
    archive = await Archive.get(
        archive.id, fetch_links=True, with_deleted=True
    )
    LOG.clear()
    await archive.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert LOG == ["before Restore p", "after Restore p"]


async def test_the_restore_cascade_with_a_writer_runs_the_after_hooks_at_commit(
    archived,
):
    folder = await Folder(name="c").insert()
    archive = await Archive(name="p", folder=folder).insert()
    archive = await Archive.get(archive.id, fetch_links=True)
    await archive.delete(link_rule=DeleteRules.DELETE_LINKS)
    archive = await Archive.get(
        archive.id, fetch_links=True, with_deleted=True
    )
    LOG.clear()
    async with BulkWriter() as writer:
        await archive.restore(
            link_rule=RestoreRules.RESTORE_LINKS, bulk_writer=writer
        )
        assert LOG == ["before Restore p", "before Restore c"]
    assert LOG == [
        "before Restore p",
        "before Restore c",
        "after Restore c",
        "after Restore p",
    ]
    back = await Archive.get(archive.id, fetch_links=True)
    assert back is not None
    assert not back.is_deleted()
    assert not back.folder.is_deleted()


def build_squads() -> tuple[Squad, Squad]:
    first, second = Squad(motto="m1"), Squad(motto="m2")
    first.cadets = [
        Cadet(callsign="c1", squad=first),
        Cadet(callsign="c2", squad=first),
    ]
    second.cadets = [Cadet(callsign="c3", squad=second)]
    return first, second


async def test_insert_many_runs_the_after_hook_of_an_owner_last(squads):
    first, second = build_squads()
    await Squad.insert_many([first, second], link_rule=WriteRules.WRITE)
    assert sorted(SEEN) == [("m1", 2), ("m2", 1)]


async def test_a_single_insert_runs_the_after_hook_of_the_owner_last(squads):
    first, _ = build_squads()
    await first.insert(link_rule=WriteRules.WRITE)
    assert SEEN == [("m1", 2)]
