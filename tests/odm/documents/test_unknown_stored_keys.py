"""A key in the stored row that the model does not declare (written by another
program) is removed by `save()` and by `replace()` alike: after either call the
row holds exactly the fields of the model, one row, nothing lost."""

from typing import Annotated

import pytest
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    DocumentNotFoundError,
    QueryError,
    RevisionConflictError,
)
from beanie.fields import Indexed
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str = ""
    price: float = 0.0


class Ledger(Document):
    name: str = ""

    class Settings:
        use_revision = True


class TrimmedNote(Document):
    name: str = ""
    note: str | None = None

    class Settings:
        keep_nulls = False


class KeptNote(Document):
    name: str = ""
    note: str | None = None


@pytest.fixture
async def database():
    async with init(Product, Ledger, TrimmedNote, KeptNote) as database:
        yield database


async def stored_with_unknown_keys(model, **fields):
    document = await model(**fields).insert()
    await model.get_pymongo_collection().update_one(
        {"_id": document.id}, {"$set": {"extra": 1, "legacy_flag": True}}
    )
    return document


async def rows(model):
    return await model.get_pymongo_collection().find({}).to_list()


async def the_only_row(model):
    stored = await rows(model)
    assert len(stored) == 1
    return stored[0]


async def test_save_removes_every_stored_key_the_model_does_not_declare(
    database,
):
    product = await stored_with_unknown_keys(Product, name="a")
    product.price = 7

    await product.save()

    assert await the_only_row(Product) == {
        "_id": product.id,
        "name": "a",
        "price": 7.0,
    }


async def test_replace_removes_every_stored_key_the_model_does_not_declare(
    database,
):
    product = await stored_with_unknown_keys(Product, name="a")
    product.price = 7

    await product.replace()

    assert await the_only_row(Product) == {
        "_id": product.id,
        "name": "a",
        "price": 7.0,
    }


async def test_save_of_a_revision_class_removes_the_unknown_keys_too(database):
    ledger = await stored_with_unknown_keys(Ledger, name="a")
    before = (await the_only_row(Ledger))["_revision_id"]
    ledger.name = "b"

    await ledger.save()

    row = await the_only_row(Ledger)
    revision = row.pop("_revision_id")
    assert row == {"_id": ledger.id, "name": "b"}
    assert revision != before
    assert revision.as_uuid() == ledger.beanie_state.revision_id


async def test_replace_of_a_revision_class_removes_the_unknown_keys_too(
    database,
):
    ledger = await stored_with_unknown_keys(Ledger, name="a")
    before = (await the_only_row(Ledger))["_revision_id"]
    ledger.name = "b"

    await ledger.replace()

    row = await the_only_row(Ledger)
    revision = row.pop("_revision_id")
    assert row == {"_id": ledger.id, "name": "b"}
    assert revision != before
    assert revision.as_uuid() == ledger.beanie_state.revision_id


async def test_save_of_a_new_document_writes_one_row_with_the_fields(
    database,
):
    product = Product(name="new", price=3)

    await product.save()

    assert await the_only_row(Product) == {
        "_id": product.id,
        "name": "new",
        "price": 3.0,
    }


async def test_save_of_a_new_revision_document_sets_the_revision(database):
    ledger = Ledger(name="new")

    await ledger.save()

    row = await the_only_row(Ledger)
    revision = row.pop("_revision_id")
    assert row == {"_id": ledger.id, "name": "new"}
    assert revision.as_uuid() == ledger.beanie_state.revision_id


async def test_save_without_nulls_removes_a_none_field_and_the_unknown_keys(
    database,
):
    note = await stored_with_unknown_keys(TrimmedNote, name="a", note="x")
    note.note = None

    await note.save()

    assert await the_only_row(TrimmedNote) == {"_id": note.id, "name": "a"}


async def test_replace_without_nulls_removes_a_none_field_and_the_unknown_keys(
    database,
):
    note = await stored_with_unknown_keys(TrimmedNote, name="a", note="x")
    note.note = None

    await note.replace()

    assert await the_only_row(TrimmedNote) == {"_id": note.id, "name": "a"}


async def test_save_with_nulls_stores_null_and_removes_the_unknown_keys(
    database,
):
    note = await stored_with_unknown_keys(KeptNote, name="a", note="x")
    note.note = None

    await note.save()

    assert await the_only_row(KeptNote) == {
        "_id": note.id,
        "name": "a",
        "note": None,
    }


async def test_a_stale_save_still_raises_a_revision_conflict(database):
    ledger = await stored_with_unknown_keys(Ledger, name="a")
    stale = await Ledger.get(ledger.id)
    ledger.name = "first"
    await ledger.save()
    stale.name = "second"

    with pytest.raises(RevisionConflictError):
        await stale.save()

    assert (await the_only_row(Ledger))["name"] == "first"


async def test_a_stale_replace_still_raises_a_revision_conflict(database):
    ledger = await stored_with_unknown_keys(Ledger, name="a")
    stale = await Ledger.get(ledger.id)
    ledger.name = "first"
    await ledger.replace()
    stale.name = "second"

    with pytest.raises(RevisionConflictError):
        await stale.replace()

    assert (await the_only_row(Ledger))["name"] == "first"


class Note(Document):
    name: str = ""

    class Settings:
        use_soft_delete = True


async def test_save_of_a_marked_row_with_deleted_keeps_the_marker_and_drops_unknown_keys():
    async with init(Note):
        note = await Note(name="a").insert()
        await note.delete()
        await Note.get_pymongo_collection().update_one(
            {"_id": note.id}, {"$set": {"extra": 1}}
        )
        marked = await Note.get(note.id, with_deleted=True)
        marked.name = "b"

        await marked.save(with_deleted=True)

        row = await the_only_row(Note)
        assert row["name"] == "b"
        assert row["_deleted_at"] is not None
        assert "extra" not in row


async def test_save_of_a_marked_row_without_with_deleted_is_refused():
    async with init(Note):
        note = await Note(name="a").insert()
        await note.delete()

        with pytest.raises(DocumentNotFoundError):
            await note.save()


async def test_queued_saves_replace_the_rows_and_insert_the_new_one(database):
    stored = await stored_with_unknown_keys(Product, name="a")
    stored.price = 3
    fresh = Product(name="b")

    async with BulkWriter() as writer:
        await stored.save(bulk_writer=writer)
        await fresh.save(bulk_writer=writer)

    by_name = {row["name"]: row for row in await rows(Product)}
    assert set(by_name) == {"a", "b"}
    assert by_name["a"]["price"] == 3
    assert "extra" not in by_name["a"]
    assert by_name["b"]["_id"] == fresh.id


async def test_save_hands_the_driver_arguments_to_the_write(database):
    driver_database = Product.get_pymongo_collection().database
    await driver_database.command("profile", 2)
    product = Product(name="a")

    await product.save(comment="the-save-tag")

    profiled = await driver_database["system.profile"].find_one(
        {"command.comment": "the-save-tag"}
    )
    assert profiled is not None


async def test_save_refuses_a_driver_argument_a_replace_does_not_take(
    database,
):
    with pytest.raises(QueryError):
        await Product(name="a").save(no_such_argument=1)


class Member(Document):
    name: Annotated[str, Indexed(unique=True)]
    nick: str = ""

    class Settings:
        use_state_management = True


async def test_save_inside_a_transaction_commits_with_it_and_rolls_back_with_it(
    database,
):
    stored = await stored_with_unknown_keys(Product, name="a")
    stored.price = 5
    client = Product.get_pymongo_collection().database.client

    async with (
        client.start_session() as session,
        await session.start_transaction(),
    ):
        await stored.save(session=session)
        await Product(name="new").save(session=session)
    names = {row["name"] for row in await rows(Product)}
    assert names == {"a", "new"}
    assert "extra" not in (
        await Product.get_pymongo_collection().find_one({"name": "a"})
    )

    async def save_then_fail(session):
        async with await session.start_transaction():
            await Product(name="lost").save(session=session)
            raise RuntimeError

    async with client.start_session() as session:
        with pytest.raises(RuntimeError):
            await save_then_fail(session)
    assert {row["name"] for row in await rows(Product)} == {"a", "new"}


async def test_save_that_clashes_on_another_unique_index_raises_the_driver_error():
    async with init(Member):
        await Member(name="taken").insert()

        with pytest.raises(DuplicateKeyError):
            await Member(name="taken").save()

        assert len(await rows(Member)) == 1


async def test_save_takes_the_saved_state_so_save_changes_has_nothing_to_write():
    async with init(Member):
        member = Member(name="a")
        await member.save()
        assert member.beanie_state.saved_state is not None
        assert member.beanie_state.is_changed is False

        member.nick = "x"
        assert member.beanie_state.is_changed is True
        await member.save()

        assert member.beanie_state.is_changed is False
        assert await member.save_changes() is None
