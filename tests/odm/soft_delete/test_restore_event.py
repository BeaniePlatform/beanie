"""`restore()` of a document runs the Restore event (before, the write,
after) and no other event (row D23, LO4, LO5). A recording hook logs the
events the write could run; the exact list is asserted, also for a cascade
(one order for every cascade)."""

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
from beanie.exceptions import SoftDeleteNotEnabledError
from beanie.fields import DeleteRules, Link, RestoreRules
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class RecordedNote(Document):
    name: str = ""

    @before_event(Restore)
    def b_restore(self):
        CALLS.append(f"before Restore {self.name}")

    @after_event(Restore)
    def a_restore(self):
        CALLS.append(f"after Restore {self.name}")

    @before_event(Insert)
    def b_insert(self):
        CALLS.append(f"before Insert {self.name}")

    @after_event(Insert)
    def a_insert(self):
        CALLS.append(f"after Insert {self.name}")

    @before_event(Replace)
    def b_replace(self):
        CALLS.append(f"before Replace {self.name}")

    @after_event(Replace)
    def a_replace(self):
        CALLS.append(f"after Replace {self.name}")

    @before_event(Save)
    def b_save(self):
        CALLS.append(f"before Save {self.name}")

    @after_event(Save)
    def a_save(self):
        CALLS.append(f"after Save {self.name}")

    @before_event(SaveChanges)
    def b_save_changes(self):
        CALLS.append(f"before SaveChanges {self.name}")

    @after_event(SaveChanges)
    def a_save_changes(self):
        CALLS.append(f"after SaveChanges {self.name}")

    @before_event(Update)
    def b_update(self):
        CALLS.append(f"before Update {self.name}")

    @after_event(Update)
    def a_update(self):
        CALLS.append(f"after Update {self.name}")

    @before_event(ValidateOnSave)
    def b_validate(self):
        CALLS.append(f"before ValidateOnSave {self.name}")

    @after_event(ValidateOnSave)
    def a_validate(self):
        CALLS.append(f"after ValidateOnSave {self.name}")

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"before Delete {self.name}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"after Delete {self.name}")


class SoftNote(RecordedNote):
    class Settings:
        use_soft_delete = True


class PlainNote(RecordedNote):
    pass


class SoftOwner(RecordedNote):
    child: Link[SoftNote] | None = None

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(SoftNote, PlainNote, SoftOwner) as database:
        CALLS.clear()
        yield database
    CALLS.clear()


async def marked(name: str = "n") -> SoftNote:
    note = await SoftNote(name=name).insert()
    await note.delete()
    CALLS.clear()
    return note


async def marked_family() -> SoftOwner:
    child = await SoftNote(name="c").insert()
    parent = await SoftOwner(name="p", child=child).insert()
    parent = await SoftOwner.get(parent.id, fetch_links=True)
    await parent.delete(link_rule=DeleteRules.DELETE_LINKS)
    parent = await SoftOwner.get(
        parent.id, fetch_links=True, with_deleted=True
    )
    CALLS.clear()
    return parent


async def test_restore_runs_the_restore_event_and_no_other(database):
    note = await marked()
    await note.restore()
    assert not note.is_deleted()
    assert CALLS == ["before Restore n", "after Restore n"]


async def test_restore_of_a_live_document_runs_no_event(database):
    note = await SoftNote(name="n").insert()
    CALLS.clear()
    await note.restore()
    assert CALLS == []


async def test_restore_of_a_class_without_soft_delete_refuses_and_runs_none(
    database,
):
    plain = await PlainNote(name="p").insert()
    CALLS.clear()
    with pytest.raises(SoftDeleteNotEnabledError):
        await plain.restore()
    assert CALLS == []


async def test_skip_actions_before_skips_only_the_before_hook(database):
    note = await marked()
    await note.restore(skip_actions=[Before])
    assert CALLS == ["after Restore n"]


async def test_skip_actions_after_skips_only_the_after_hook(database):
    note = await marked()
    await note.restore(skip_actions=[After])
    assert CALLS == ["before Restore n"]


async def test_skip_actions_by_the_name_of_the_function(database):
    note = await marked()
    await note.restore(skip_actions=["a_restore"])
    assert CALLS == ["before Restore n"]


async def test_skip_actions_on_owner_runs_no_hook_but_restores(database):
    note = await marked()
    await note.restore(skip_actions_on=SkipActionsOn.OWNER)
    assert CALLS == []
    assert not note.is_deleted()


async def test_a_restore_with_a_writer_runs_after_the_write_is_applied(
    database,
):
    note = await marked()
    async with BulkWriter() as writer:
        await note.restore(bulk_writer=writer)
        assert CALLS == ["before Restore n"]
    assert CALLS == ["before Restore n", "after Restore n"]
    back = await SoftNote.get(note.id)
    assert back is not None
    assert not back.is_deleted()


async def test_the_restore_cascade_runs_the_restore_event_for_every_document(
    database,
):
    parent = await marked_family()
    await parent.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert CALLS == [
        "before Restore p",
        "before Restore c",
        "after Restore c",
        "after Restore p",
    ]


async def test_the_restore_cascade_with_skip_on_owner_keeps_the_link_hooks(
    database,
):
    parent = await marked_family()
    await parent.restore(
        link_rule=RestoreRules.RESTORE_LINKS,
        skip_actions_on=SkipActionsOn.OWNER,
    )
    assert CALLS == ["before Restore c", "after Restore c"]


async def test_the_restore_cascade_with_skip_on_owner_and_links_runs_none(
    database,
):
    parent = await marked_family()
    await parent.restore(
        link_rule=RestoreRules.RESTORE_LINKS,
        skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
    )
    assert CALLS == []
    assert not parent.is_deleted()
    assert not parent.child.is_deleted()


async def test_a_linked_document_that_is_not_marked_runs_no_restore(database):
    child = await SoftNote(name="c").insert()
    parent = await SoftOwner(name="p", child=child).insert()
    parent = await SoftOwner.get(parent.id, fetch_links=True)
    await parent.delete()
    parent = await SoftOwner.get(
        parent.id, fetch_links=True, with_deleted=True
    )
    CALLS.clear()
    await parent.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert CALLS == ["before Restore p", "after Restore p"]


async def test_restore_on_a_query_runs_no_hook(database):
    note = await marked()
    await SoftNote.find(SoftNote.id == note.id, with_deleted=True).restore()
    assert CALLS == []
    back = await SoftNote.get(note.id)
    assert back is not None
    assert not back.is_deleted()


async def test_the_restore_cascade_with_a_writer_runs_after_the_write(
    database,
):
    parent = await marked_family()
    async with BulkWriter() as writer:
        await parent.restore(
            link_rule=RestoreRules.RESTORE_LINKS, bulk_writer=writer
        )
        assert CALLS == ["before Restore p", "before Restore c"]
    assert CALLS == [
        "before Restore p",
        "before Restore c",
        "after Restore c",
        "after Restore p",
    ]
    back = await SoftOwner.get(parent.id, fetch_links=True)
    assert back is not None
    assert not back.is_deleted()
    assert not back.child.is_deleted()
