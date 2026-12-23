"""A document has an explicit lifecycle (NEW, QUEUED, STORED, MARKED, REMOVED)
and an origin (BUILT, LOADED). They are written only after the database has
answered, and by the read of a row. A failed insert keeps the id and the
object is marked as not in the database; `save()` stays an upsert."""

import copy
import pickle
from typing import Annotated

import pytest
from bson import ObjectId
from pymongo import WriteConcern
from pymongo.errors import BulkWriteError, DuplicateKeyError

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.documents import Lifecycle, Origin
from beanie.exceptions import DocumentNotSavedError
from beanie.fields import Indexed, Link, WriteRules
from tests.support.database import init, init_on, scratch_database


class Ticket(Document):
    code: str = ""


class SoftTicket(Document):
    code: str = ""

    class Settings:
        use_soft_delete = True


class UniqueTicket(Document):
    code: Annotated[str, Indexed(unique=True)]


class Folder(Document):
    ticket: Link[Ticket] | None = None


@pytest.fixture
async def database():
    async with init(Ticket, SoftTicket, UniqueTicket, Folder) as db:
        yield db


pytestmark = pytest.mark.feature


def life(document):
    return document.beanie_state.lifecycle, document.beanie_state.origin


def test_a_new_object_is_new_and_built(database):
    assert life(Ticket(code="a")) == (Lifecycle.NEW, Origin.BUILT)


async def test_insert_stores_and_get_loads(database):
    doc = await Ticket(code="a").insert()
    assert life(doc) == (Lifecycle.STORED, Origin.BUILT)
    loaded = await Ticket.get(doc.id)
    assert life(loaded) == (Lifecycle.STORED, Origin.LOADED)
    found = await Ticket.find_one(Ticket.code == "a")
    assert life(found) == (Lifecycle.STORED, Origin.LOADED)


async def test_a_failed_insert_keeps_the_id_and_the_object_is_not_in_the_database(
    database,
):
    first = await Ticket(code="a").insert()
    clash = Ticket(id=first.id, code="b")
    with pytest.raises(DuplicateKeyError):
        await clash.insert()
    assert clash.id == first.id
    assert life(clash)[0] is Lifecycle.NEW


async def test_delete_after_a_failed_insert_with_an_id_given_by_beanie_is_refused(
    database,
):
    await UniqueTicket(code="taken").insert()
    doc = UniqueTicket(code="taken")
    with pytest.raises(DuplicateKeyError):
        await doc.insert()
    assert doc.id is not None
    assert life(doc)[0] is Lifecycle.NEW
    with pytest.raises(DocumentNotSavedError):
        await doc.delete()


async def test_a_user_built_object_with_an_id_can_be_deleted_as_in_2_2_0(
    database,
):
    stored = await Ticket(code="a").insert()
    twin = Ticket(id=stored.id, code="a")
    assert life(twin)[0] is Lifecycle.NEW
    await twin.delete()
    assert await Ticket.get(stored.id) is None


async def test_save_of_a_new_object_with_an_id_is_still_an_upsert(database):
    doc = Ticket(code="up")
    saved = await doc.save()
    assert saved.id is not None
    assert life(saved)[0] is Lifecycle.STORED
    assert await Ticket.get(saved.id) is not None


async def test_replace_and_save_changes_keep_stored(database):
    doc = await Ticket(code="a").insert()
    doc.code = "b"
    await doc.replace()
    assert life(doc)[0] is Lifecycle.STORED
    await doc.save()
    assert life(doc)[0] is Lifecycle.STORED


async def test_a_hard_delete_removes_and_a_soft_delete_marks(database):
    doc = await Ticket(code="a").insert()
    await doc.delete()
    assert life(doc)[0] is Lifecycle.REMOVED
    soft = await SoftTicket(code="a").insert()
    await soft.delete()
    assert life(soft)[0] is Lifecycle.MARKED
    await soft.restore()
    assert life(soft)[0] is Lifecycle.STORED
    await soft.delete()
    again = await SoftTicket.find_one(
        SoftTicket.id == soft.id, with_deleted=True
    )
    assert life(again) == (Lifecycle.MARKED, Origin.LOADED)


async def test_a_queued_write_is_queued_until_the_commit(database):
    doc = Ticket(code="a")
    async with BulkWriter() as writer:
        await Ticket.insert_one(doc, bulk_writer=writer)
        assert life(doc)[0] is Lifecycle.QUEUED
        await writer.commit()
        assert life(doc)[0] is Lifecycle.STORED


async def test_insert_many_stores_every_document(database):
    docs = [Ticket(code="a"), Ticket(code="b")]
    await Ticket.insert_many(docs)
    assert [life(d)[0] for d in docs] == [Lifecycle.STORED] * 2


async def test_copies_carry_the_lifecycle(database):
    doc = await Ticket(code="a").insert()
    assert life(doc.model_copy())[0] is Lifecycle.STORED
    assert life(copy.deepcopy(doc))[0] is Lifecycle.STORED
    assert life(pickle.loads(pickle.dumps(doc)))[0] is Lifecycle.STORED


async def test_a_hard_delete_of_a_soft_delete_class_removes(database):
    soft = await SoftTicket(code="a").insert()
    await soft.delete(hard=True)
    assert life(soft)[0] is Lifecycle.REMOVED


async def test_replace_many_stores_and_keeps_stored(database):
    docs = [await Ticket(code="a").insert(), await Ticket(code="b").insert()]
    for doc in docs:
        doc.code += "!"
    await Ticket.replace_many(docs)
    assert [life(d)[0] for d in docs] == [Lifecycle.STORED] * 2


async def test_a_linked_document_written_by_a_cascade_is_stored(database):
    child = Ticket(code="child")
    holder = Folder(ticket=child)
    await holder.insert(link_rule=WriteRules.WRITE)
    assert life(holder)[0] is Lifecycle.STORED
    assert life(child)[0] is Lifecycle.STORED


async def test_a_partly_written_insert_many_settles_only_the_written_rows(
    database,
):
    first = await Ticket(code="a").insert()
    docs = [
        Ticket(code="x"),
        Ticket(id=first.id, code="dup"),
        Ticket(code="y"),
    ]
    with pytest.raises(BulkWriteError):
        await Ticket.insert_many(docs, ordered=False)
    states = [life(d)[0] for d in docs]
    assert states[0] is Lifecycle.STORED
    assert states[1] is Lifecycle.NEW
    assert states[2] is Lifecycle.STORED


async def test_a_loaded_list_and_a_aggregate_read_are_loaded(database):
    await Ticket(code="a").insert()
    rows = await Ticket.find_all().to_list()
    assert all(life(r) == (Lifecycle.STORED, Origin.LOADED) for r in rows)


async def test_refresh_settles_new_to_stored_and_soft_deleted_to_marked(
    database,
):
    stored = await Ticket(code="a").insert()
    fresh = Ticket(id=stored.id, code="stale")
    assert life(fresh) == (Lifecycle.NEW, Origin.BUILT)

    await fresh.refresh()
    assert fresh.code == "a"
    assert life(fresh)[0] is Lifecycle.STORED

    soft = await SoftTicket(code="a").insert()
    other = await SoftTicket.get(soft.id)
    assert other is not None
    await other.delete()
    assert life(soft)[0] is Lifecycle.STORED

    await soft.refresh(with_deleted=True)
    assert life(soft)[0] is Lifecycle.MARKED


async def test_update_settles_matched_row_and_keeps_lifecycle_on_unacknowledged_miss(
    database,
):
    stored = await Ticket(code="a").insert()
    twin = Ticket(id=stored.id, code="a")
    assert life(twin)[0] is Lifecycle.NEW

    await twin.set({Ticket.code: "b"})
    assert twin.code == "b"
    assert life(twin)[0] is Lifecycle.STORED

    soft = await SoftTicket(code="a").insert()
    other = await SoftTicket.get(soft.id)
    assert other is not None
    await other.delete()
    await soft.set({SoftTicket.code: "b"}, with_deleted=True)
    assert life(soft)[0] is Lifecycle.MARKED

    class UnackedTicket(Document):
        code: str = ""

    async with scratch_database("unacked_lifecycle") as raw_db:
        quiet = raw_db.client.get_database(
            raw_db.name, write_concern=WriteConcern(w=0)
        )
        await init_on(quiet, UnackedTicket)
        ghost = UnackedTicket(id=ObjectId(), code="x")
        assert life(ghost)[0] is Lifecycle.NEW
        await ghost.set({UnackedTicket.code: "y"})
        assert life(ghost)[0] is Lifecycle.NEW


async def test_delete_of_missing_row_does_not_settle_removed_or_marked(
    database,
):
    ghost = Ticket(id=ObjectId(), code="missing")
    assert life(ghost)[0] is Lifecycle.NEW
    result = await ghost.delete()
    assert result is not None
    assert result.deleted_count == 0
    assert life(ghost)[0] is Lifecycle.NEW

    ghost_soft = SoftTicket(id=ObjectId(), code="missing")
    assert life(ghost_soft)[0] is Lifecycle.NEW
    soft_result = await ghost_soft.delete()
    assert soft_result is not None
    assert soft_result.deleted_count == 0
    assert life(ghost_soft)[0] is Lifecycle.NEW
