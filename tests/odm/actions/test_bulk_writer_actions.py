"""A write that is given a bulk writer only queues the operation: the before
actions ran at the call, the baseline, the new revision id in memory and the
after actions wait until the database has applied it, once per operation, in
the order of the queue. A failed commit does the work of the operations that
were applied; an error of an after action reaches the caller of `commit()`
and the other work is done all the same, the first error is raised and the
others are notes on it."""

import asyncio
from typing import Annotated

import pytest
from pymongo.errors import OperationFailure

from beanie import Document
from beanie.actions import (
    Delete,
    Insert,
    Replace,
    Save,
    SaveChanges,
    Update,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.fields import FileRule, Link, StoredFile, WriteRules
from tests.support.database import init, init_with_client_options
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

log: list[str] = []


class Ticket(Document):
    name: str = "q"
    amount: int = 0

    class Settings:
        use_state_management = True
        state_management_save_previous = True
        use_revision = True

    @before_event(Insert, Replace, Save, SaveChanges, Delete)
    def before_hook(self):
        log.append(f"before {self.name}")

    @after_event(Insert, Replace, Save, SaveChanges, Delete)
    def after_hook(self):
        log.append(f"after {self.name}")

    @after_event(Update)
    def after_update(self):
        log.append(f"update {self.name}")


class Exploder(Document):
    name: str = "boom"

    @after_event(Insert)
    def explode(self):
        raise RuntimeError("after hook failed")


class Chain(Document):
    name: str = "c"

    @after_event(Insert)
    def first(self):
        log.append("first")
        raise ValueError("first failed")

    @after_event(Insert)
    def second(self):
        log.append("second")


class SoftTicket(Document):
    name: str = "s"

    class Settings:
        use_soft_delete = True

    @after_event(Delete)
    def after_delete(self):
        log.append(f"after delete {self.name}")


class Page(Document):
    name: str = "child"

    @after_event(Insert)
    def after_child(self):
        log.append("after child")


class Book(Document):
    name: str = "parent"
    page: Link[Page] | None = None

    @after_event(Insert)
    def after_parent(self):
        log.append("after parent")


class Audit(Document):
    name: str = "a"

    class Settings:
        use_state_management = True
        use_revision = True

    @before_event(Insert)
    def before_insert(self):
        log.append(f"before {self.name}")

    @after_event(Insert)
    def after_insert(self):
        log.append(f"after {self.name}")
        if self.name.startswith("cancel"):
            raise asyncio.CancelledError(self.name)
        if self.name.startswith("fail"):
            raise RuntimeError(f"hook failed for {self.name}")


@pytest.fixture
async def ready():
    async with init(Ticket, Exploder, Chain, SoftTicket, Page, Book, Audit):
        log.clear()
        yield


async def stored_revision(document):
    stored = await type(document).get(document.id)
    return stored.beanie_state.revision_id


# --------------------------------------------------------------- the four


async def test_a_queued_insert_waits_for_the_commit(ready):
    doc = Ticket(name="a")
    async with BulkWriter() as writer:
        await Ticket.insert_one(doc, bulk_writer=writer)
        # the id is made now, the rest waits
        assert doc.id is not None
        assert log == ["before a"]
        assert doc.beanie_state.saved_state is None
        assert doc.beanie_state.revision_id is None
    assert log == ["before a", "after a"]
    assert doc.beanie_state.saved_state is not None
    assert doc.beanie_state.revision_id is not None
    assert doc.beanie_state.revision_id == await stored_revision(doc)


async def test_a_queued_replace_waits_for_the_commit(ready):
    doc = await Ticket(name="r").insert()
    old_revision = doc.beanie_state.revision_id
    old_saved = doc.beanie_state.saved_state
    log.clear()
    doc.amount = 5
    async with BulkWriter() as writer:
        await doc.replace(bulk_writer=writer)
        assert log == ["before r"]
        assert doc.beanie_state.revision_id == old_revision
        assert doc.beanie_state.saved_state == old_saved
    assert log == ["before r", "after r"]
    assert doc.beanie_state.revision_id != old_revision
    assert doc.beanie_state.revision_id == await stored_revision(doc)
    assert doc.beanie_state.saved_state["amount"] == 5
    assert doc.beanie_state.previous_saved_state == old_saved


async def test_a_queued_save_waits_for_the_commit_and_runs_no_update_hook(
    ready,
):
    doc = await Ticket(name="s").insert()
    old_revision = doc.beanie_state.revision_id
    old_saved = doc.beanie_state.saved_state
    log.clear()
    doc.amount = 6
    async with BulkWriter() as writer:
        await doc.save(bulk_writer=writer)
        assert log == ["before s"]
        assert doc.beanie_state.revision_id == old_revision
        assert doc.beanie_state.saved_state == old_saved
    assert sorted(log) == ["after s", "before s"]
    assert log.count("after s") == 1
    assert doc.beanie_state.revision_id == await stored_revision(doc)
    assert doc.beanie_state.revision_id != old_revision
    assert doc.beanie_state.saved_state["amount"] == 6
    assert doc.beanie_state.previous_saved_state == old_saved


async def test_a_queued_save_changes_waits_for_the_commit(ready):
    doc = await Ticket(name="c").insert()
    old_revision = doc.beanie_state.revision_id
    old_saved = doc.beanie_state.saved_state
    log.clear()
    doc.amount = 7
    async with BulkWriter() as writer:
        await doc.save_changes(bulk_writer=writer)
        assert log == ["before c"]
        assert doc.beanie_state.revision_id == old_revision
        assert doc.beanie_state.saved_state == old_saved
        assert doc.beanie_state.is_changed is True
    assert log.count("after c") == 1
    assert "update c" not in log
    assert doc.beanie_state.is_changed is False
    assert doc.beanie_state.revision_id == await stored_revision(doc)


async def test_a_queued_update_method_waits_for_the_commit(ready):
    doc = await Ticket(name="u").insert()
    old_saved = doc.beanie_state.saved_state
    log.clear()
    async with BulkWriter() as writer:
        await doc.set({"amount": 8}, bulk_writer=writer)
        assert log == []
        assert doc.beanie_state.saved_state == old_saved
    assert log == ["update u"]
    stored = await Ticket.get(doc.id)
    assert stored.amount == 8


async def test_a_queued_update_method_does_not_refresh_the_object(ready):
    doc = await Ticket(name="n").insert()
    async with BulkWriter() as writer:
        await doc.set({"amount": 8}, bulk_writer=writer)
    stored = await Ticket.get(doc.id)
    assert stored.amount == 8
    assert doc.amount == 0


async def test_a_queued_delete_waits_for_the_commit(ready):
    doc = await Ticket(name="d").insert()
    log.clear()
    async with BulkWriter() as writer:
        result = await doc.delete(bulk_writer=writer)
        assert result is None
        assert log == ["before d"]
        assert await Ticket.get(doc.id) is not None
    assert log == ["before d", "after d"]
    assert await Ticket.get(doc.id) is None


async def test_a_queued_soft_delete_waits_for_the_commit(ready):
    doc = await SoftTicket(name="x").insert()
    async with BulkWriter() as writer:
        await doc.delete(bulk_writer=writer)
        assert log == []
        assert doc.is_deleted() is False
    assert log == ["after delete x"]
    assert doc.is_deleted() is True
    row = await SoftTicket.get_pymongo_collection().find_one({"_id": doc.id})
    assert row["_deleted_at"] is not None


async def test_the_work_of_all_operations_runs_in_the_queue_order(ready):
    docs = [Ticket(name=name) for name in "abc"]
    async with BulkWriter() as writer:
        for doc in docs:
            await Ticket.insert_one(doc, bulk_writer=writer)
        assert log == ["before a", "before b", "before c"]
    assert log[3:] == ["after a", "after b", "after c"]


async def test_the_after_hook_of_a_queued_insert_runs_when_the_block_ends(
    ready,
):
    doc = Ticket(name="blk")
    writer = BulkWriter()
    await Ticket.insert_one(doc, bulk_writer=writer)
    assert "after blk" not in log
    await writer.commit()
    assert log == ["before blk", "after blk"]
    # a second commit has nothing left and does not run it again
    await writer.commit()
    assert log == ["before blk", "after blk"]


async def test_a_cascade_queues_every_linked_document_with_its_own_work(
    ready,
):
    book = Book(page=Page(name="kid"))
    async with BulkWriter() as writer:
        await Book.insert_one(
            book, bulk_writer=writer, link_rule=WriteRules.WRITE
        )
        assert log == []
    assert log == ["after child", "after parent"]


# ------------------------------------------------------- a failed commit


async def test_a_failed_commit_runs_the_work_of_the_applied_operations_once(
    ready,
):
    taken = await Ticket(name="taken").insert()
    log.clear()
    first = Ticket(name="g1")
    clash = Ticket(id=taken.id, name="clash")
    last = Ticket(name="g2")
    writer = BulkWriter()
    for doc in (first, clash, last):
        await Ticket.insert_one(doc, bulk_writer=writer)
    with pytest.raises(OperationFailure):
        await writer.commit()
    # the first insert was applied, the clash failed, the last was not sent
    assert log.count("after g1") == 1
    assert "after clash" not in log
    assert "after g2" not in log
    assert first.beanie_state.saved_state is not None
    assert clash.beanie_state.saved_state is None
    assert last.beanie_state.saved_state is None
    assert clash.beanie_state.revision_id is None
    assert len(writer.operations) == 2
    # the row that was in the way is gone: the second commit goes on
    await Ticket.get_pymongo_collection().delete_one({"_id": taken.id})
    await writer.commit()
    assert log.count("after g1") == 1
    assert log.count("after clash") == 1
    assert log.count("after g2") == 1
    assert clash.beanie_state.saved_state is not None
    assert last.beanie_state.saved_state is not None
    assert log.index("after clash") < log.index("after g2")


async def test_an_error_of_an_after_hook_reaches_the_caller_of_commit(ready):
    writer = BulkWriter()
    await Exploder.insert_one(Exploder(), bulk_writer=writer)
    with pytest.raises(RuntimeError, match="after hook failed"):
        await writer.commit()
    # the row is written all the same
    assert await Exploder.find_all().count() == 1
    await writer.commit()


async def test_the_hooks_of_one_event_stop_at_the_first_error_on_a_commit(
    ready,
):
    writer = BulkWriter()
    await Chain.insert_one(Chain(), bulk_writer=writer)
    with pytest.raises(ValueError, match="first failed"):
        await writer.commit()
    assert log == ["first"]


async def test_the_hooks_of_one_event_stop_at_the_first_error_on_a_direct_write(
    ready,
):
    with pytest.raises(ValueError, match="first failed"):
        await Chain().insert()
    assert log == ["first"]


async def test_an_error_of_one_after_hook_does_not_stop_the_other_work(ready):
    good = Ticket(name="after the boom")
    writer = BulkWriter()
    await Exploder.insert_one(Exploder(), bulk_writer=writer)
    await Ticket.insert_one(good, bulk_writer=writer)
    with pytest.raises(RuntimeError):
        await writer.commit()
    assert log.count("after after the boom") == 1
    assert good.beanie_state.saved_state is not None


async def test_an_unordered_writer_does_the_work_of_every_applied_operation(
    ready,
):
    taken = await Ticket(name="taken").insert()
    log.clear()
    first = Ticket(name="u1")
    clash = Ticket(id=taken.id, name="uclash")
    last = Ticket(name="u2")
    writer = BulkWriter(ordered=False)
    for doc in (first, clash, last):
        await Ticket.insert_one(doc, bulk_writer=writer)
    with pytest.raises(OperationFailure):
        await writer.commit()
    assert log.count("after u1") == 1
    assert log.count("after u2") == 1
    assert "after uclash" not in log
    assert clash.beanie_state.saved_state is None
    assert len(writer.operations) == 1


async def test_an_error_of_an_after_hook_does_not_hide_the_failed_commit(
    ready,
):
    taken = await Ticket(name="taken").insert()
    writer = BulkWriter()
    await Exploder.insert_one(Exploder(), bulk_writer=writer)
    await Ticket.insert_one(Ticket(id=taken.id), bulk_writer=writer)
    with pytest.raises(OperationFailure) as caught:
        await writer.commit()
    assert any(
        "after hook failed" in note
        for note in getattr(caught.value, "__notes__", [])
    )


async def test_a_save_changes_that_queues_nothing_finishes_at_once(ready):
    doc = await Ticket(name="same").insert()
    log.clear()
    async with BulkWriter() as writer:
        assert await doc.save_changes(bulk_writer=writer) is None
        # nothing is queued, so nothing waits for a commit, and a clean
        # document runs no hook (Roman 1055 A)
        assert log == []
        assert len(writer.operations) == 0


async def test_an_operation_queued_during_a_commit_is_not_lost_or_finished(
    ready,
):
    first = Ticket(name="sending")
    late = Ticket(name="late")
    writer = BulkWriter()
    await Ticket.insert_one(first, bulk_writer=writer)

    async def queue_late():
        await Ticket.insert_one(late, bulk_writer=writer)

    await asyncio.gather(writer.commit(), queue_late())
    # the first operation was sent, the late one only waits in the queue
    assert first.beanie_state.saved_state is not None
    assert "after late" not in log
    assert late.beanie_state.saved_state is None
    assert await Ticket.get(late.id) is None
    assert len(writer.operations) == 1
    # the next commit sends it and does its work once
    await writer.commit()
    assert log.count("after sending") == 1
    assert log.count("after late") == 1
    assert late.beanie_state.saved_state is not None
    assert await Ticket.get(late.id) is not None


# ---------------------------------------------------- failures of the work


async def queue(writer, *names):
    documents = [Audit(name=name) for name in names]
    for document in documents:
        await Audit.insert_one(document, bulk_writer=writer)
    return documents


async def leave_the_block(writer, documents):
    async with writer:
        documents.extend(await queue(writer, "x", "y"))
        raise ValueError("left the block")


async def test_a_cancellation_in_one_hook_does_not_stop_the_other_work(ready):
    writer = BulkWriter()
    first, cancelling, last = await queue(writer, "one", "cancel", "three")
    with pytest.raises(asyncio.CancelledError):
        await writer.commit()
    # every applied operation got its work, also those around the one whose
    # hook was cancelled
    assert log.count("after one") == 1
    assert log.count("after cancel") == 1
    assert log.count("after three") == 1
    for document in (first, cancelling, last):
        assert document.beanie_state.saved_state is not None
        assert document.beanie_state.revision_id is not None


async def test_a_cancellation_comes_before_the_errors_of_hooks(ready):
    writer = BulkWriter()
    await queue(writer, "fail one", "cancel two", "fail three")
    with pytest.raises(asyncio.CancelledError):
        await writer.commit()
    assert "after fail three" in log


async def test_a_cancellation_after_a_failed_send_is_raised_after_the_work(
    ready,
):
    taken = await Audit(name="taken").insert()
    log.clear()
    writer = BulkWriter()
    for document in (
        Audit(name="cancel first"),
        Audit(name="fine"),
        Audit(id=taken.id, name="clash"),
    ):
        await Audit.insert_one(document, bulk_writer=writer)
    with pytest.raises(asyncio.CancelledError):
        await writer.commit()
    assert log.count("after cancel first") == 1
    assert log.count("after fine") == 1
    assert "after clash" not in log


async def test_the_first_failing_hook_is_raised_and_the_others_are_notes(
    ready,
):
    writer = BulkWriter()
    await queue(writer, "ok", "fail first", "fail second")
    with pytest.raises(
        RuntimeError, match="hook failed for fail first"
    ) as raised:
        await writer.commit()
    notes = getattr(raised.value, "__notes__", [])
    assert len(notes) == 1
    assert "Audit" in notes[0]
    assert "hook failed for fail second" in notes[0]
    # the work of all the operations is done all the same
    assert log.count("after ok") == 1
    assert log.count("after fail second") == 1


async def test_a_block_left_by_an_error_sends_nothing_and_does_no_work(ready):
    writer = BulkWriter()
    documents: list[Audit] = []
    with pytest.raises(ValueError, match="left the block"):
        await leave_the_block(writer, documents)
    assert await Audit.find_all().count() == 0
    assert len(writer.operations) == 0
    # before hooks ran at the call, no after work ran
    assert log == ["before x", "before y"]
    for document in documents:
        assert document.beanie_state.saved_state is None
        assert document.beanie_state.revision_id is None
    # the writer is usable again, and nothing of the old queue comes back
    await writer.commit()
    assert await Audit.find_all().count() == 0


async def test_an_operation_queued_during_a_failing_commit_stays_in_the_queue(
    ready,
):
    taken = await Audit(name="taken").insert()
    log.clear()
    writer = BulkWriter()
    clash = Audit(id=taken.id, name="clash")
    await Audit.insert_one(clash, bulk_writer=writer)
    late = Audit(name="late")

    async def queue_late():
        await Audit.insert_one(late, bulk_writer=writer)

    results = await asyncio.gather(
        writer.commit(), queue_late(), return_exceptions=True
    )
    assert isinstance(results[0], OperationFailure)
    # the clash stays, and so does the late operation, which was not sent
    assert len(writer.operations) == 2
    assert "after late" not in log
    assert late.beanie_state.saved_state is None


# ------------------------------------- a failing file store (a failpoint)


class RevFile(Document):
    name: str = "r"
    avatar: Annotated[StoredFile, FileRule(max_size=1_000_000)] = StoredFile()

    class Settings:
        use_revision = True

    @after_event(Replace)
    def after_replace(self):
        log.append("after replace")
        if self.name == "hook fails":
            raise RuntimeError("replace hook failed")


@pytest.fixture
async def file_store():
    """`RevFile` bound to a database whose client has an appName, so that a
    failpoint fails only its commands."""
    async with init_with_client_options(
        RevFile,
        client_options={"appName": unique_app_name()},
        skip_search_indexes=True,
    ) as thrown:
        log.clear()
        yield thrown


async def stored_with_a_new_file(name: str) -> RevFile:
    doc = RevFile(name=name)
    await doc.avatar.upload(b"one", filename="1.bin")
    await doc.insert()
    await doc.avatar.upload(b"two", filename="2.bin")
    return doc


def file_store_down(thrown):
    bucket = f"{RevFile.get_pymongo_collection().name}_files.files"
    return failpoint(
        thrown.client,
        data={
            "failCommands": ["delete"],
            "errorCode": 2,
            "namespace": f"{thrown.name}.{bucket}",
        },
    )


async def test_a_failing_file_store_does_not_skip_the_after_hooks(file_store):
    doc = await stored_with_a_new_file("r")
    async with file_store_down(file_store):
        writer = BulkWriter()
        await doc.replace(bulk_writer=writer)
        with pytest.raises(OperationFailure):
            await writer.commit()
    assert "after replace" in log


async def test_the_other_errors_are_notes_on_the_first(file_store):
    doc = await stored_with_a_new_file("hook fails")
    async with file_store_down(file_store):
        writer = BulkWriter()
        await doc.replace(bulk_writer=writer)
        with pytest.raises(OperationFailure) as caught:
            await writer.commit()
    # the file step comes first in the order of the steps
    notes = getattr(caught.value, "__notes__", [])
    assert any("replace hook failed" in note for note in notes)
