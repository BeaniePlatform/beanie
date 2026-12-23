"""The table of the actions page, one test per cell: a recording hook on every
event, before and after, lists exactly which events an operation fires, in
order. `Class.b|a.Event` is the before or after hook of an event;
`--queued--` marks the moment a bulk writer has taken the operation (before
`commit()`). Operations on a query run no hooks (the work happens in the
database and no document is loaded). With a bulk writer the before hooks ran
when the operation was queued, the after hooks run at `commit()`."""

from collections.abc import Awaitable, Callable
from inspect import isawaitable
from typing import Any

import pytest

import beanie.actions as actions
from beanie import Document
from beanie.actions import (
    ActionDirections,
    Delete,
    EventTypes,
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
from beanie.fields import DeleteRules, Link, RestoreRules, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.contract

LOG: list[str] = []


class Recording(Document):
    n: int = 0

    @before_event(Insert)
    def before_insert(self):
        LOG.append(f"{type(self).__name__}.before.Insert")

    @after_event(Insert)
    def after_insert(self):
        LOG.append(f"{type(self).__name__}.after.Insert")

    @before_event(Replace)
    def before_replace(self):
        LOG.append(f"{type(self).__name__}.before.Replace")

    @after_event(Replace)
    def after_replace(self):
        LOG.append(f"{type(self).__name__}.after.Replace")

    @before_event(Save)
    def before_save(self):
        LOG.append(f"{type(self).__name__}.before.Save")

    @after_event(Save)
    def after_save(self):
        LOG.append(f"{type(self).__name__}.after.Save")

    @before_event(SaveChanges)
    def before_save_changes(self):
        LOG.append(f"{type(self).__name__}.before.SaveChanges")

    @after_event(SaveChanges)
    def after_save_changes(self):
        LOG.append(f"{type(self).__name__}.after.SaveChanges")

    @before_event(ValidateOnSave)
    def before_validate_on_save(self):
        LOG.append(f"{type(self).__name__}.before.ValidateOnSave")

    @after_event(ValidateOnSave)
    def after_validate_on_save(self):
        LOG.append(f"{type(self).__name__}.after.ValidateOnSave")

    @before_event(Delete)
    def before_delete(self):
        LOG.append(f"{type(self).__name__}.before.Delete")

    @after_event(Delete)
    def after_delete(self):
        LOG.append(f"{type(self).__name__}.after.Delete")

    @before_event(Update)
    def before_update(self):
        LOG.append(f"{type(self).__name__}.before.Update")

    @after_event(Update)
    def after_update(self):
        LOG.append(f"{type(self).__name__}.after.Update")

    @before_event(Restore)
    def before_restore(self):
        LOG.append(f"{type(self).__name__}.before.Restore")

    @after_event(Restore)
    def after_restore(self):
        LOG.append(f"{type(self).__name__}.after.Restore")


class Note(Recording):
    class Settings:
        use_state_management = True


class SoftNote(Recording):
    class Settings:
        use_state_management = True
        use_soft_delete = True


class Page(Recording):
    pass


class Book(Recording):
    page: Link[Page] | None = None


class SoftPage(Recording):
    class Settings:
        use_soft_delete = True


class SoftBook(Recording):
    page: Link[SoftPage] | None = None

    class Settings:
        use_soft_delete = True


class Plain(Document):
    """A class that is not a soft delete class and runs the Restore hooks."""

    n: int = 0

    @before_event(Restore)
    def before_restore(self):
        LOG.append("Plain.before.Restore")


MODELS = [Note, SoftNote, Page, Book, SoftPage, SoftBook, Plain]


@pytest.fixture
async def ready():
    async with init(*MODELS):
        LOG.clear()
        yield


def short(entry: str) -> str:
    if entry == "--queued--":
        return entry
    cls, direction, event = entry.split(".")
    return f"{cls}.{direction[0]}.{event}"


# ---- setups: what exists before the operation (its hooks are not counted)
Setup = Callable[[], Awaitable[Any] | Any]


async def note():
    return await Note(n=1).insert()


async def soft_note():
    return await SoftNote(n=1).insert()


async def marked_soft_note():
    document = await SoftNote(n=1).insert()
    await document.delete()
    return document


async def two_notes():
    await Note.insert_many([Note(n=1), Note(n=2)])
    return await Note.find_all().to_list()


async def book_with_saved_page():
    return Book(n=1, page=await Page(n=1).insert())


def book_with_new_page():
    return Book(n=1, page=Page(n=1))


async def book_written():
    book = Book(n=1, page=Page(n=1))
    await book.insert(link_rule=WriteRules.WRITE)
    return book


async def soft_book_written():
    book = SoftBook(n=1, page=SoftPage(n=1))
    await book.insert(link_rule=WriteRules.WRITE)
    return book


async def soft_book_deleted():
    book = await soft_book_written()
    await book.delete(link_rule=DeleteRules.DELETE_LINKS)
    return book


def nothing():
    return None


async def run_setup(setup: Setup) -> Any:
    subject = setup()
    if isawaitable(subject):
        subject = await subject
    return subject


# ---- operations
async def a_save(document):
    document.n = 5
    await document.save()


async def a_replace(document):
    document.n = 5
    await document.replace()


async def a_save_changes(document):
    document.n = 5
    await document.save_changes()


async def a_replace_many(documents):
    for document in documents:
        document.n += 1
    await Note.replace_many(documents)


async def a_restore_query(_):
    await SoftNote.find(with_deleted=True).restore()


CELLS = {
    "insert": (nothing, lambda _: Note(n=1).insert()),
    "insert_many": (
        nothing,
        lambda _: Note.insert_many([Note(n=1), Note(n=2)]),
    ),
    "save new": (nothing, lambda _: Note(n=1).save()),
    "save existing": (note, a_save),
    "replace": (note, a_replace),
    "save_changes": (note, a_save_changes),
    "update doc": (note, lambda d: d.update({"$set": {"n": 5}})),
    "set": (note, lambda d: d.set({"n": 5})),
    "inc": (note, lambda d: d.inc({"n": 1})),
    "delete plain": (note, lambda d: d.delete()),
    "delete soft": (soft_note, lambda d: d.delete()),
    "delete soft hard=True": (soft_note, lambda d: d.delete(hard=True)),
    "delete of a marked document": (marked_soft_note, lambda d: d.delete()),
    "restore": (marked_soft_note, lambda d: d.restore()),
    "restore of a live document": (soft_note, lambda d: d.restore()),
    "replace_many": (two_notes, a_replace_many),
    "delete_all plain": (note, lambda _: Note.delete_all()),
    "delete_all soft": (soft_note, lambda _: SoftNote.delete_all()),
    "find().update": (
        note,
        lambda _: Note.find().update({"$set": {"n": 9}}),
    ),
    "update_all": (
        note,
        lambda _: Note.update_all({"$set": {"n": 9}}),
    ),
    "find().delete": (note, lambda _: Note.find().delete()),
    "find().delete soft": (soft_note, lambda _: SoftNote.find().delete()),
    "find().restore": (marked_soft_note, a_restore_query),
    "refresh": (note, lambda d: d.refresh()),
    "insert WRITE cascade (linked saved)": (
        book_with_saved_page,
        lambda o: o.insert(link_rule=WriteRules.WRITE),
    ),
    "insert WRITE cascade (linked new)": (
        book_with_new_page,
        lambda o: o.insert(link_rule=WriteRules.WRITE),
    ),
    "delete DELETE_LINKS": (
        book_written,
        lambda o: o.delete(link_rule=DeleteRules.DELETE_LINKS),
    ),
    "soft delete DELETE_LINKS": (
        soft_book_written,
        lambda o: o.delete(link_rule=DeleteRules.DELETE_LINKS),
    ),
    "save WRITE cascade": (
        book_with_new_page,
        lambda o: o.save(link_rule=WriteRules.WRITE),
    ),
    "replace WRITE cascade": (
        book_written,
        lambda o: o.replace(link_rule=WriteRules.WRITE),
    ),
    "insert_many WRITE": (
        book_with_new_page,
        lambda o: Book.insert_many([o], link_rule=WriteRules.WRITE),
    ),
    "restore RESTORE_LINKS": (
        soft_book_deleted,
        lambda o: o.restore(link_rule=RestoreRules.RESTORE_LINKS),
    ),
}

EXPECTED = {
    "insert": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.Insert",
        "Note.a.Insert",
    ],
    "insert_many": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.Insert",
        "Note.b.Insert",
        "Note.a.Insert",
        "Note.a.Insert",
    ],
    "save new": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.Save",
        "Note.a.Save",
    ],
    "save existing": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.Save",
        "Note.a.Save",
    ],
    "replace": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.Replace",
        "Note.a.Replace",
    ],
    "save_changes": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.SaveChanges",
        "Note.a.SaveChanges",
    ],
    "update doc": [
        "Note.b.Update",
        "Note.a.Update",
    ],
    "set": [
        "Note.b.Update",
        "Note.a.Update",
    ],
    "inc": [
        "Note.b.Update",
        "Note.a.Update",
    ],
    "delete plain": [
        "Note.b.Delete",
        "Note.a.Delete",
    ],
    "delete soft": [
        "SoftNote.b.Delete",
        "SoftNote.a.Delete",
    ],
    "delete soft hard=True": [
        "SoftNote.b.Delete",
        "SoftNote.a.Delete",
    ],
    "restore": [
        "SoftNote.b.Restore",
        "SoftNote.a.Restore",
    ],
    "replace_many": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.Replace",
        "Note.b.Replace",
        "Note.a.Replace",
        "Note.a.Replace",
    ],
    "delete_all plain": [],
    "delete_all soft": [],
    "find().update": [],
    "update_all": [],
    "find().delete": [],
    "find().delete soft": [],
    "find().restore": [],
    "refresh": [],
    "delete of a marked document": [],
    "restore of a live document": [],
    "insert WRITE cascade (linked saved)": [
        "Book.b.ValidateOnSave",
        "Book.a.ValidateOnSave",
        "Book.b.Insert",
        "Page.b.ValidateOnSave",
        "Page.a.ValidateOnSave",
        "Page.b.Save",
        "Page.a.Save",
        "Book.a.Insert",
    ],
    "insert WRITE cascade (linked new)": [
        "Book.b.ValidateOnSave",
        "Book.a.ValidateOnSave",
        "Book.b.Insert",
        "Page.b.ValidateOnSave",
        "Page.a.ValidateOnSave",
        "Page.b.Insert",
        "Page.a.Insert",
        "Book.a.Insert",
    ],
    "delete DELETE_LINKS": [
        "Book.b.Delete",
        "Page.b.Delete",
        "Page.a.Delete",
        "Book.a.Delete",
    ],
    "soft delete DELETE_LINKS": [
        "SoftBook.b.Delete",
        "SoftPage.b.Delete",
        "SoftPage.a.Delete",
        "SoftBook.a.Delete",
    ],
    "restore RESTORE_LINKS": [
        "SoftBook.b.Restore",
        "SoftPage.b.Restore",
        "SoftPage.a.Restore",
        "SoftBook.a.Restore",
    ],
    "W insert_one": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.Insert",
        "--queued--",
        "Note.a.Insert",
    ],
    "W insert_many": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.Insert",
        "--queued--",
        "Note.a.Insert",
    ],
    "W save": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.Save",
        "--queued--",
        "Note.a.Save",
    ],
    "W replace": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.Replace",
        "--queued--",
        "Note.a.Replace",
    ],
    "W update doc": [
        "Note.b.Update",
        "--queued--",
        "Note.a.Update",
    ],
    "W delete": [
        "Note.b.Delete",
        "--queued--",
        "Note.a.Delete",
    ],
    "W soft delete": [
        "SoftNote.b.Delete",
        "--queued--",
        "SoftNote.a.Delete",
    ],
    "W find().update": [
        "--queued--",
    ],
    "W find().delete": [
        "--queued--",
    ],
    "save WRITE cascade": [
        "Book.b.ValidateOnSave",
        "Book.a.ValidateOnSave",
        "Book.b.Save",
        "Page.b.ValidateOnSave",
        "Page.a.ValidateOnSave",
        "Page.b.Insert",
        "Page.a.Insert",
        "Book.a.Save",
    ],
    "replace WRITE cascade": [
        "Book.b.ValidateOnSave",
        "Book.a.ValidateOnSave",
        "Book.b.Replace",
        "Page.b.ValidateOnSave",
        "Page.a.ValidateOnSave",
        "Page.b.Replace",
        "Page.a.Replace",
        "Book.a.Replace",
    ],
    "insert_many WRITE": [
        "Book.b.ValidateOnSave",
        "Book.a.ValidateOnSave",
        "Book.b.Insert",
        "Page.b.ValidateOnSave",
        "Page.a.ValidateOnSave",
        "Page.b.Insert",
        "Page.a.Insert",
        "Book.a.Insert",
    ],
    "W save_changes": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.SaveChanges",
        "--queued--",
        "Note.a.SaveChanges",
    ],
    # a clean document: no validation, no hook, nothing queued (Roman 1055 A)
    "W save_changes with nothing changed": ["--queued--"],
    "W restore": [
        "SoftNote.b.Restore",
        "--queued--",
        "SoftNote.a.Restore",
    ],
    "W replace_many": [
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.ValidateOnSave",
        "Note.a.ValidateOnSave",
        "Note.b.Replace",
        "Note.b.Replace",
        "--queued--",
        "Note.a.Replace",
        "Note.a.Replace",
    ],
    "W insert WRITE cascade": [
        "Book.b.ValidateOnSave",
        "Book.a.ValidateOnSave",
        "Book.b.Insert",
        "Page.b.ValidateOnSave",
        "Page.a.ValidateOnSave",
        "Page.b.Insert",
        "--queued--",
        "Page.a.Insert",
        "Book.a.Insert",
    ],
}


@pytest.mark.parametrize("name", list(CELLS))
async def test_a_cell_fires_exactly_its_events(ready, name):
    setup, act = CELLS[name]
    subject = await run_setup(setup)
    LOG.clear()
    await act(subject)
    assert [short(entry) for entry in LOG] == EXPECTED[name]


# ---- with a bulk writer: before hooks at queueing, after hooks at commit
async def w_save(document, writer):
    document.n = 7
    await document.save(bulk_writer=writer)


async def w_replace(document, writer):
    document.n = 8
    await document.replace(bulk_writer=writer)


async def w_save_changes(document, writer):
    document.n = 9
    await document.save_changes(bulk_writer=writer)


async def w_save_changes_nothing_changed(document, writer):
    await document.save_changes(bulk_writer=writer)


async def w_replace_many(documents, writer):
    for document in documents:
        document.n += 1
    await Note.replace_many(documents, bulk_writer=writer)


WRITER_CELLS = {
    "W insert_one": (
        nothing,
        lambda _, w: Note.insert_one(Note(n=1), bulk_writer=w),
    ),
    "W insert_many": (
        nothing,
        lambda _, w: Note.insert_many([Note(n=1)], bulk_writer=w),
    ),
    "W save": (note, w_save),
    "W replace": (note, w_replace),
    "W save_changes": (note, w_save_changes),
    "W save_changes with nothing changed": (
        note,
        w_save_changes_nothing_changed,
    ),
    "W restore": (marked_soft_note, lambda d, w: d.restore(bulk_writer=w)),
    "W replace_many": (two_notes, w_replace_many),
    "W insert WRITE cascade": (
        book_with_new_page,
        lambda o, w: Book.insert_one(
            o, link_rule=WriteRules.WRITE, bulk_writer=w
        ),
    ),
    "W update doc": (
        note,
        lambda d, w: d.update({"$set": {"n": 3}}, bulk_writer=w),
    ),
    "W delete": (note, lambda d, w: d.delete(bulk_writer=w)),
    "W soft delete": (soft_note, lambda d, w: d.delete(bulk_writer=w)),
    "W find().update": (
        note,
        lambda _, w: Note.find().update({"$set": {"n": 1}}, bulk_writer=w),
    ),
    "W find().delete": (
        note,
        lambda _, w: Note.find().delete(bulk_writer=w),
    ),
}


@pytest.mark.parametrize("name", list(WRITER_CELLS))
async def test_a_writer_cell_fires_exactly_its_events(ready, name):
    setup, act = WRITER_CELLS[name]
    subject = await run_setup(setup)
    writer = BulkWriter()
    LOG.clear()
    await act(subject, writer)
    LOG.append("--queued--")
    await writer.commit()
    assert [short(entry) for entry in LOG] == EXPECTED[name]


async def test_restore_of_a_class_without_soft_delete_refuses_and_runs_none(
    ready,
):
    plain = await Plain(n=1).insert()
    LOG.clear()
    with pytest.raises(SoftDeleteNotEnabledError) as caught:
        await plain.restore()
    assert LOG == []
    assert caught.value.beanie_code == "soft_delete_not_enabled"
    assert caught.value.beanie_hint


def test_the_events_and_directions_are_str_enums_with_the_short_names():
    assert EventTypes.INSERT == "INSERT"
    assert Insert is EventTypes.INSERT
    assert Replace is EventTypes.REPLACE
    assert Save is EventTypes.SAVE
    assert SaveChanges is EventTypes.SAVE_CHANGES
    assert ValidateOnSave is EventTypes.VALIDATE_ON_SAVE
    assert Delete is EventTypes.DELETE
    assert Update is EventTypes.UPDATE
    assert Restore is EventTypes.RESTORE
    assert Restore.value == "RESTORE"
    assert actions.Before is ActionDirections.BEFORE
    assert actions.After is ActionDirections.AFTER
    assert [e.value for e in EventTypes] == [e.name for e in EventTypes]
    assert {m.value for m in SkipActionsOn} == {"OWNER", "OWNER_AND_LINKS"}
    assert "Restore" in actions.__all__
