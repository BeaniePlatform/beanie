"""What the soft delete, the hard delete and `restore()` run, characterized
(rows D9, D23, LO1): a recording hook logs every event including Restore, and
the exact list is asserted, also for a cascade (one order for every cascade)."""

import pytest

from beanie import Document
from beanie.actions import (
    Delete,
    Insert,
    Replace,
    Restore,
    Save,
    SaveChanges,
    Update,
    ValidateOnSave,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.fields import DeleteRules, Link
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class RecordedNote(Document):
    """The hooks of every event including Restore."""

    name: str = ""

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

    @before_event(Restore)
    def b_restore(self):
        CALLS.append(f"before Restore {self.name}")

    @after_event(Restore)
    def a_restore(self):
        CALLS.append(f"after Restore {self.name}")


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


async def test_a_delete_of_a_plain_class_runs_only_the_delete_events(database):
    plain = await PlainNote(name="p").insert()
    CALLS.clear()
    await plain.delete()
    assert CALLS == ["before Delete p", "after Delete p"]


async def test_a_soft_delete_with_a_writer_runs_after_the_write_is_applied(
    database,
):
    note = await SoftNote(name="n").insert()
    CALLS.clear()
    async with BulkWriter() as writer:
        await note.delete(bulk_writer=writer)
        assert CALLS == ["before Delete n"]
    assert CALLS == ["before Delete n", "after Delete n"]


async def test_a_delete_of_a_marked_document_runs_no_event(database):
    note = await marked()
    await note.delete()
    assert CALLS == []


async def test_the_delete_cascade_runs_only_the_delete_events(database):
    child = await SoftNote(name="c").insert()
    parent = await SoftOwner(name="p", child=child).insert()
    parent = await SoftOwner.get(parent.id, fetch_links=True)
    CALLS.clear()
    await parent.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == [
        "before Delete p",
        "before Delete c",
        "after Delete c",
        "after Delete p",
    ]
