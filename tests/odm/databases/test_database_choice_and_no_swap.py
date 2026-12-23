"""Document database choice rules and no ambient database swap in methods.

Three databases: default (A), secondary (B), and foreign (C). A document loaded
from B remembers B: outside a block and in a block of B its writes and
refreshes work on B; in a block of C writes and refreshes raise
`DatabaseMismatchError` without side effects; link fetches read from the
document's own database; hooks run where the caller is; cascades write linked
documents to the owner's database while their hooks run where the caller is.

Also verifies via AST inspection of `beanie._odm` that only `use_database` /
`bound_database` / `clear_database_state` mutate the ambient `_current`
context variable.
"""

import ast
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from bson import DBRef

from beanie import Document
from beanie._odm.queries.scope import deleted_key_of
from beanie._odm.revision import revision_key_of
from beanie._odm.utils.driver_errors import DuplicateKeyDriverError
from beanie.actions import (
    Delete,
    Insert,
    Replace,
    Restore,
    Save,
    SaveChanges,
    Update,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.database import Database, add_database
from beanie.exceptions import (
    DatabaseMismatchError,
    RevisionConflictError,
    StateNotSavedError,
    UsageError,
)
from beanie.fields import DeleteRules, Link, RestoreRules, WriteRules
from tests.support.database import (
    init_on,
    scratch_database,
    unique_database_name,
)
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature


class Owner(Document):
    name: str


class InventoryItem(Document):
    name: str
    stock: int = 0
    owner: Link[Owner] | None = None

    class Settings:
        use_state_management = True
        use_revision = True
        use_soft_delete = True


class AuditNote(Document):
    text: str


class HookedRecord(Document):
    name: str

    @after_event(Insert)
    async def note_insert(self) -> None:
        await AuditNote(text=self.name).insert()

    @after_event(Save)
    async def note_save(self) -> None:
        await AuditNote(text=f"saved-{self.name}").insert()

    @after_event(Replace)
    async def note_replace(self) -> None:
        await AuditNote(text=f"replaced-{self.name}").insert()

    @after_event(Delete)
    async def note_delete(self) -> None:
        await AuditNote(text=f"deleted-{self.name}").insert()


class RecordHolder(Document):
    name: str
    record: Link[HookedRecord] | None = None


class TrackedRecord(Document):
    name: str
    stock: int = 0

    @after_event(SaveChanges)
    async def note_save_changes(self) -> None:
        await AuditNote(text=f"changes-{self.name}").insert()

    @after_event(Update)
    async def note_update(self) -> None:
        await AuditNote(text=f"updated-{self.name}").insert()

    @after_event(Insert)
    async def note_insert(self) -> None:
        await AuditNote(text=f"inserted-{self.name}").insert()

    @before_event(Insert)
    async def note_before_insert(self) -> None:
        await AuditNote(text=f"inserting-{self.name}").insert()

    class Settings:
        use_state_management = True
        use_revision = True


class SoftRecord(Document):
    name: str

    @after_event(Restore)
    async def note_restore(self) -> None:
        await AuditNote(text=f"restored-{self.name}").insert()

    @after_event(Delete)
    async def note_delete(self) -> None:
        await AuditNote(text=f"deleted-{self.name}").insert()

    class Settings:
        use_soft_delete = True


class SoftHolder(Document):
    name: str
    soft: Link[SoftRecord] | None = None

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def three():
    async with scratch_database("choice_a") as primary:
        client = primary.client
        secondary = client[unique_database_name("choice_b")]
        foreign = client[unique_database_name("choice_c")]
        models = [
            Owner,
            InventoryItem,
            HookedRecord,
            AuditNote,
            RecordHolder,
            SoftRecord,
            SoftHolder,
            TrackedRecord,
        ]
        await init_on(primary, *models)
        await add_database(secondary, document_models=models)
        await add_database(foreign, document_models=models)
        try:
            yield primary, secondary, foreign
        finally:
            await client.drop_database(secondary.name)
            await client.drop_database(foreign.name)


async def _loaded_from_secondary(
    secondary: Any, foreign: Any
) -> InventoryItem:
    async with Database(secondary):
        owner = await Owner(name="owner-b").insert()
        item = await InventoryItem(name="item-x", owner=owner).insert()
    async with Database(foreign):
        await Owner(id=owner.id, name="owner-c").insert()
    async with Database(secondary):
        loaded = await InventoryItem.get(item.id)
        assert loaded is not None
        return loaded


async def _item_row(database: Any, item: InventoryItem) -> Any:
    return await database[InventoryItem.beanie_model.collection_name].find_one(
        {"_id": item.id}
    )


def _is_soft_deleted(row: dict[str, Any]) -> bool:
    return row.get(deleted_key_of(InventoryItem)) is not None


async def _call_in(block: Any, make_call: Any) -> Any:
    if block is None:
        return await make_call()
    async with Database(block):
        return await make_call()


WRITES = {
    "save": lambda doc: doc.save(),
    "save_changes": lambda doc: doc.save_changes(),
    "replace": lambda doc: doc.replace(),
    "set": lambda doc: doc.set({InventoryItem.stock: 5}),
    "inc": lambda doc: doc.inc({InventoryItem.stock: 1}),
    "update": lambda doc: doc.update({"$set": {"stock": 5}}),
    "delete": lambda doc: doc.delete(),
}

STOCK_AFTER = {
    "save": 7,
    "save_changes": 7,
    "replace": 7,
    "set": 5,
    "inc": 1,
    "update": 5,
}


@pytest.mark.parametrize("op", WRITES)
@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_a_write_goes_to_the_database_of_the_document(three, op, where):
    primary, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    if op in ("save", "save_changes", "replace"):
        item.stock = 7
    block = None if where == "no block" else secondary
    await _call_in(block, lambda: WRITES[op](item))
    row = await _item_row(secondary, item)
    assert row is not None
    if op == "delete":
        assert _is_soft_deleted(row)
    else:
        assert row["stock"] == STOCK_AFTER[op]
    assert await _item_row(primary, item) is None
    assert await _item_row(foreign, item) is None


@pytest.mark.parametrize("op", WRITES)
async def test_a_write_in_a_block_of_another_database_is_refused(three, op):
    primary, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    if op in ("save", "save_changes", "replace"):
        item.stock = 7
    before = await _item_row(secondary, item)
    with pytest.raises(DatabaseMismatchError) as raised:
        await _call_in(foreign, lambda: WRITES[op](item))
    assert secondary.name in str(raised.value)
    assert foreign.name in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint
    assert await _item_row(secondary, item) == before
    assert await _item_row(primary, item) is None
    assert await _item_row(foreign, item) is None


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_refresh_reads_the_database_of_the_document(three, where):
    _, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    await secondary[InventoryItem.beanie_model.collection_name].update_one(
        {"_id": item.id}, {"$set": {"stock": 3}}
    )
    await _call_in(None if where == "no block" else secondary, item.refresh)
    assert item.stock == 3


async def test_refresh_in_a_block_of_another_database_is_refused(three):
    _, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    with pytest.raises(DatabaseMismatchError) as raised:
        await _call_in(foreign, item.refresh)
    assert secondary.name in str(raised.value)
    assert foreign.name in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint


async def test_restore_in_the_database_of_the_document(three):
    _, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    await item.delete()
    assert _is_soft_deleted(await _item_row(secondary, item))
    await _call_in(secondary, item.restore)
    assert not _is_soft_deleted(await _item_row(secondary, item))
    await item.delete()
    with pytest.raises(DatabaseMismatchError) as raised:
        await _call_in(foreign, item.restore)
    assert secondary.name in str(raised.value)
    assert foreign.name in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint
    assert _is_soft_deleted(await _item_row(secondary, item))


async def test_a_second_insert_of_a_loaded_document_is_a_duplicate_of_its_own_database(
    three,
):
    _, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    for block in (None, secondary):
        with pytest.raises(DuplicateKeyDriverError, match=r"duplicate|E11000"):
            await _call_in(block, item.insert)
    with pytest.raises(DatabaseMismatchError) as raised:
        await _call_in(foreign, item.insert)
    assert secondary.name in str(raised.value)
    assert foreign.name in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint


@pytest.mark.parametrize("where", ["no block", "block of B", "block of C"])
async def test_the_links_are_fetched_from_the_database_of_the_document(
    three, where
):
    primary, secondary, foreign = three
    owners_col = Owner.beanie_model.collection_name
    item = await _loaded_from_secondary(secondary, foreign)
    assert isinstance(item.owner, Link)
    block = {"no block": None, "block of B": secondary, "block of C": foreign}[
        where
    ]
    await _call_in(block, item.fetch_all_links)
    assert isinstance(item.owner, Owner)
    assert item.owner.name == "owner-b"
    assert item.owner.remembered_database() is secondary
    item.owner.name = "owner-b-updated"
    await item.owner.save()
    stored = await secondary[owners_col].find_one({"_id": item.owner.id})
    assert stored is not None
    assert stored["name"] == "owner-b-updated"
    assert await primary[owners_col].count_documents({}) == 0
    foreign_owner = await foreign[owners_col].find_one({"_id": item.owner.id})
    assert foreign_owner is not None
    assert foreign_owner["name"] == "owner-c"


@pytest.mark.parametrize("where", ["no block", "block of B", "block of C"])
async def test_fetch_link_reads_the_database_of_the_document(three, where):
    primary, secondary, foreign = three
    owners_col = Owner.beanie_model.collection_name
    item = await _loaded_from_secondary(secondary, foreign)
    block = {"no block": None, "block of B": secondary, "block of C": foreign}[
        where
    ]
    await _call_in(block, lambda: item.fetch_link("owner"))
    assert isinstance(item.owner, Owner)
    assert item.owner.name == "owner-b"
    assert item.owner.remembered_database() is secondary
    item.owner.name = "owner-b-fetched"
    await item.owner.save()
    stored = await secondary[owners_col].find_one({"_id": item.owner.id})
    assert stored is not None
    assert stored["name"] == "owner-b-fetched"
    assert await primary[owners_col].count_documents({}) == 0


async def test_a_found_document_with_fetched_links_is_from_the_block(three):
    _, secondary, foreign = three
    async with Database(secondary):
        owner_b = await Owner(name="owner-b").insert()
        await InventoryItem(name="item-y", owner=owner_b).insert()
    async with Database(foreign):
        await Owner(id=owner_b.id, name="owner-c").insert()
        await InventoryItem(name="item-y", owner=owner_b).insert()
    async with Database(secondary):
        found_b = await InventoryItem.find_one(
            InventoryItem.name == "item-y", fetch_links=True
        )
    async with Database(foreign):
        found_c = await InventoryItem.find_one(
            InventoryItem.name == "item-y", fetch_links=True
        )
    assert found_b is not None
    assert isinstance(found_b.owner, Owner)
    assert found_c is not None
    assert isinstance(found_c.owner, Owner)
    assert found_b.owner.name == "owner-b"
    assert found_c.owner.name == "owner-c"


@pytest.mark.parametrize("block_name", ["none", "b", "c"])
async def test_a_new_document_is_inserted_into_the_block(three, block_name):
    primary, secondary, foreign = three
    block = {"none": None, "b": secondary, "c": foreign}[block_name]
    target = {"none": primary, "b": secondary, "c": foreign}[block_name]
    item = InventoryItem(name="new-item")
    await _call_in(block, item.insert)
    assert await _item_row(target, item) is not None
    for other in (primary, secondary, foreign):
        if other is not target:
            assert await _item_row(other, item) is None
    item.stock = 4
    await item.save()
    assert (await _item_row(target, item))["stock"] == 4


async def test_the_hook_of_an_insert_writes_in_the_block_of_the_caller(three):
    primary, _, foreign = three
    notes_col = AuditNote.beanie_model.collection_name
    async with Database(foreign):
        await HookedRecord(name="in-c").insert()
    await HookedRecord(name="no-block").insert()
    assert await foreign[notes_col].count_documents({"text": "in-c"}) == 1
    assert await primary[notes_col].count_documents({"text": "in-c"}) == 0
    assert await primary[notes_col].count_documents({"text": "no-block"}) == 1


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_the_hook_of_a_loaded_document_writes_in_the_block_of_the_caller(
    three, where
):
    primary, secondary, foreign = three
    notes_col = AuditNote.beanie_model.collection_name
    async with Database(secondary):
        hooked = await HookedRecord(name="entry").insert()
        hooked = await HookedRecord.get(hooked.id)
    assert hooked is not None
    block = None if where == "no block" else secondary
    await _call_in(block, hooked.save)
    target = primary if block is None else secondary
    assert (
        await target[notes_col].count_documents({"text": "saved-entry"}) == 1
    )
    for other in (primary, secondary, foreign):
        if other is not target:
            assert (
                await other[notes_col].count_documents({"text": "saved-entry"})
                == 0
            )


async def test_the_hook_of_a_refused_save_does_not_run(three):
    primary, secondary, foreign = three
    notes_col = AuditNote.beanie_model.collection_name
    async with Database(secondary):
        hooked = await HookedRecord(name="entry").insert()
    with pytest.raises(DatabaseMismatchError) as raised:
        await _call_in(foreign, hooked.save)
    assert secondary.name in str(raised.value)
    assert foreign.name in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint
    for database in (primary, secondary, foreign):
        assert (
            await database[notes_col].count_documents({"text": "saved-entry"})
            == 0
        )


@pytest.mark.parametrize("where", ["no block", "block of B", "block of C"])
@pytest.mark.parametrize("how", ["fetch", "fetch_one", "fetch_list"])
async def test_link_fetch_reads_the_database_of_the_document(
    three, where, how
):
    _, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    block = {"no block": None, "block of B": secondary, "block of C": foreign}[
        where
    ]
    link = item.owner
    assert isinstance(link, Link)
    calls = {
        "fetch": lambda: link.fetch(),
        "fetch_one": lambda: Link.fetch_one(link),
        "fetch_list": lambda: Link.fetch_list([link]),
    }
    result = await _call_in(block, calls[how])
    if how == "fetch_list":
        (result,) = result
    assert result.name == "owner-b"
    assert result.remembered_database() is secondary
    result.name = f"owner-b-{how}"
    await result.save()
    stored = await secondary[Owner.beanie_model.collection_name].find_one(
        {"_id": result.id}
    )
    assert stored is not None
    assert stored["name"] == f"owner-b-{how}"


async def test_the_block_is_the_same_after_a_call_that_checks_document_db(
    three,
):
    _, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    async with Database(foreign):
        with pytest.raises(DatabaseMismatchError) as raised:
            await item.save()
        assert secondary.name in str(raised.value)
        assert foreign.name in str(raised.value)
        assert "Build a new document" in raised.value.beanie_hint
        await item.fetch_all_links()
        inside = InventoryItem(name="after")
        await inside.insert()
    assert await _item_row(foreign, inside) is not None
    assert await _item_row(secondary, inside) is None


async def test_an_update_of_a_changed_document_is_refused_not_lost(three):
    _, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    item.stock = 99
    with pytest.raises(UsageError) as raised:
        await item.set({InventoryItem.stock: 5})
    assert "change" in str(raised.value).lower()
    assert "save" in raised.value.beanie_hint.lower()
    assert (await _item_row(secondary, item))["stock"] == 0


@pytest.mark.parametrize("where", ["no block", "block of B", "block of C"])
async def test_a_link_put_on_a_loaded_document_reads_its_database(
    three, where
):
    _, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    assert isinstance(item.owner, Link)
    ident = item.owner.ref.id
    item.owner = Link(DBRef(Owner.beanie_model.collection_name, ident), Owner)
    block = {"no block": None, "block of B": secondary, "block of C": foreign}[
        where
    ]
    await _call_in(block, lambda: item.fetch_link("owner"))
    assert isinstance(item.owner, Owner)
    assert item.owner.name == "owner-b"


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_the_hook_of_a_replace_writes_in_the_block_of_the_caller(
    three, where
):
    primary, secondary, foreign = three
    notes_col = AuditNote.beanie_model.collection_name
    async with Database(secondary):
        hooked = await HookedRecord(name="rep").insert()
        hooked = await HookedRecord.get(hooked.id)
    assert hooked is not None
    await _call_in(None if where == "no block" else secondary, hooked.replace)
    target = primary if where == "no block" else secondary
    query = {"text": "replaced-rep"}
    assert await target[notes_col].count_documents(query) == 1
    for other in (primary, secondary, foreign):
        if other is not target:
            assert await other[notes_col].count_documents(query) == 0


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_a_new_linked_document_of_a_cascade_goes_to_the_owner_database(
    three, where
):
    primary, secondary, foreign = three
    owners_col = Owner.beanie_model.collection_name
    item = await _loaded_from_secondary(secondary, foreign)
    fresh = Owner(name="fresh")
    item.owner = fresh
    await _call_in(
        None if where == "no block" else secondary,
        lambda: item.replace(link_rule=WriteRules.WRITE),
    )
    query = {"name": "fresh"}
    assert await secondary[owners_col].count_documents(query) == 1
    assert await primary[owners_col].count_documents(query) == 0
    assert await foreign[owners_col].count_documents(query) == 0
    remembered = fresh.remembered_database()
    assert remembered is not None
    assert remembered.name == secondary.name


async def test_an_unbound_linked_document_of_a_cascade_is_written_in_the_owner_database(
    three,
):
    primary, secondary, _ = three
    hooked_col = HookedRecord.beanie_model.collection_name
    async with Database(secondary):
        hooked = await HookedRecord(name="orig").insert()
        holder = await RecordHolder(name="holder", record=hooked).insert()
        holder = await RecordHolder.get(holder.id)
    assert holder is not None
    holder.record = HookedRecord(id=hooked.id, name="updated")
    await holder.replace(link_rule=WriteRules.WRITE)
    row = await secondary[hooked_col].find_one({"_id": hooked.id})
    assert row is not None
    assert row["name"] == "updated"
    assert await primary[hooked_col].count_documents({}) == 0


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_the_hook_of_a_linked_replace_in_a_cascade_runs_where_the_caller_is(
    three, where
):
    primary, secondary, _ = three
    notes_col = AuditNote.beanie_model.collection_name
    hooked_col = HookedRecord.beanie_model.collection_name
    async with Database(secondary):
        hooked = await HookedRecord(name="lh").insert()
        holder = await RecordHolder(name="holder", record=hooked).insert()
        holder = await RecordHolder.get(holder.id, fetch_links=True)
    assert holder is not None
    assert isinstance(holder.record, HookedRecord)
    holder.record.name = "lh-next"
    await _call_in(
        None if where == "no block" else secondary,
        lambda: holder.replace(link_rule=WriteRules.WRITE),
    )
    query = {"text": "replaced-lh-next"}
    there, elsewhere = (
        (primary, secondary) if where == "no block" else (secondary, primary)
    )
    assert await there[notes_col].count_documents(query) == 1
    assert await elsewhere[notes_col].count_documents(query) == 0
    assert (
        await secondary[hooked_col].count_documents({"name": "lh-next"}) == 1
    )


async def test_a_replace_of_a_document_that_changed_says_so_from_its_database(
    three,
):
    _, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    await secondary[InventoryItem.beanie_model.collection_name].update_one(
        {"_id": item.id},
        {"$set": {revision_key_of(InventoryItem): str(uuid4())}},
    )
    item.stock = 9
    with pytest.raises(RevisionConflictError) as raised:
        await item.replace()
    assert "revision" in str(raised.value).lower()
    assert "ignore_revision=True" in raised.value.beanie_hint


async def test_a_new_linked_document_of_a_save_cascade_goes_to_the_owner_database(
    three,
):
    primary, secondary, foreign = three
    owners_col = Owner.beanie_model.collection_name
    item = await _loaded_from_secondary(secondary, foreign)
    fresh = Owner(name="fresh-save")
    item.owner = fresh
    await item.save(link_rule=WriteRules.WRITE)
    query = {"name": "fresh-save"}
    assert await secondary[owners_col].count_documents(query) == 1
    assert await primary[owners_col].count_documents(query) == 0
    assert await foreign[owners_col].count_documents(query) == 0


async def test_an_unbound_linked_document_of_a_save_cascade_is_written_in_the_owner_database(
    three,
):
    primary, secondary, _ = three
    hooked_col = HookedRecord.beanie_model.collection_name
    async with Database(secondary):
        hooked = await HookedRecord(name="orig").insert()
        holder = await RecordHolder(name="holder", record=hooked).insert()
        holder = await RecordHolder.get(holder.id)
    assert holder is not None
    holder.record = HookedRecord(id=hooked.id, name="saved-next")
    await holder.save(link_rule=WriteRules.WRITE)
    row = await secondary[hooked_col].find_one({"_id": hooked.id})
    assert row is not None
    assert row["name"] == "saved-next"
    assert await primary[hooked_col].count_documents({}) == 0


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_the_hook_of_a_linked_save_in_a_cascade_runs_where_the_caller_is(
    three, where
):
    primary, secondary, _ = three
    notes_col = AuditNote.beanie_model.collection_name
    hooked_col = HookedRecord.beanie_model.collection_name
    async with Database(secondary):
        hooked = await HookedRecord(name="sh").insert()
        holder = await RecordHolder(name="holder", record=hooked).insert()
        holder = await RecordHolder.get(holder.id, fetch_links=True)
    assert holder is not None
    assert isinstance(holder.record, HookedRecord)
    holder.record.name = "sh-next"
    await _call_in(
        None if where == "no block" else secondary,
        lambda: holder.save(link_rule=WriteRules.WRITE),
    )
    query = {"text": "saved-sh-next"}
    there, elsewhere = (
        (primary, secondary) if where == "no block" else (secondary, primary)
    )
    assert await there[notes_col].count_documents(query) == 1
    assert await elsewhere[notes_col].count_documents(query) == 0
    assert (
        await secondary[hooked_col].count_documents({"name": "sh-next"}) == 1
    )


async def test_a_save_of_a_document_that_changed_says_so_from_its_database(
    three,
):
    _, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    await secondary[InventoryItem.beanie_model.collection_name].update_one(
        {"_id": item.id},
        {"$set": {revision_key_of(InventoryItem): str(uuid4())}},
    )
    item.stock = 9
    with pytest.raises(RevisionConflictError) as raised:
        await item.save()
    assert "revision" in str(raised.value).lower()
    assert "ignore_revision=True" in raised.value.beanie_hint


async def test_cascade_refuses_linked_document_already_bound_to_another_database(
    three,
):
    _, secondary, foreign = three
    item = await _loaded_from_secondary(secondary, foreign)
    async with Database(foreign):
        foreign_owner = await Owner(name="owned-by-c").insert()
    item.owner = foreign_owner
    with pytest.raises(DatabaseMismatchError) as raised:
        await item.save(link_rule=WriteRules.WRITE)
    assert foreign.name in str(raised.value)
    assert secondary.name in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint


async def _soft_pair_in_secondary(secondary: Any) -> SoftHolder:
    async with Database(secondary):
        soft = await SoftRecord(name="soft-one").insert()
        holder = await SoftHolder(name="soft-holder", soft=soft).insert()
        await holder.delete(link_rule=DeleteRules.DELETE_LINKS)
        loaded = await SoftHolder.get(
            holder.id, fetch_links=True, with_deleted=True
        )
        assert loaded is not None
        return loaded


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_a_restore_cascade_writes_in_the_owner_database_and_its_hook_runs_where_the_caller_is(
    three, where
):
    primary, secondary, _ = three
    notes_col = AuditNote.beanie_model.collection_name
    soft_col = SoftRecord.beanie_model.collection_name
    holder_col = SoftHolder.beanie_model.collection_name
    holder = await _soft_pair_in_secondary(secondary)
    soft = holder.soft
    await _call_in(
        None if where == "no block" else secondary,
        lambda: holder.restore(link_rule=RestoreRules.RESTORE_LINKS),
    )
    for col_name in (soft_col, holder_col):
        assert (
            await secondary[col_name].count_documents({"_deleted_at": None})
            == 1
        )
    there, elsewhere = (
        (primary, secondary) if where == "no block" else (secondary, primary)
    )
    query = {"text": "restored-soft-one"}
    assert await there[notes_col].count_documents(query) == 1
    assert await elsewhere[notes_col].count_documents(query) == 0
    assert await primary[soft_col].count_documents({}) == 0
    assert soft is not None


async def test_an_unbound_linked_document_of_a_restore_cascade_is_restored_in_the_owner_database(
    three,
):
    primary, secondary, _ = three
    notes_col = AuditNote.beanie_model.collection_name
    soft_col = SoftRecord.beanie_model.collection_name
    holder = await _soft_pair_in_secondary(secondary)
    assert isinstance(holder.soft, SoftRecord)
    soft_id = holder.soft.id
    stub = SoftRecord(id=soft_id, name="soft-one")
    stub._set_deleted_at(datetime.now(UTC))
    holder.soft = stub
    await holder.restore(link_rule=RestoreRules.RESTORE_LINKS)
    row = await secondary[soft_col].find_one({"_id": soft_id})
    assert row is not None
    assert row["_deleted_at"] is None
    assert await primary[soft_col].count_documents({}) == 0
    query = {"text": "restored-soft-one"}
    assert await primary[notes_col].count_documents(query) == 1
    assert await secondary[notes_col].count_documents(query) == 0


@pytest.mark.parametrize("block_name", ["none", "b", "c"])
async def test_a_new_linked_document_of_an_insert_cascade_goes_with_the_owner(
    three, block_name
):
    primary, secondary, foreign = three
    owners_col = Owner.beanie_model.collection_name
    block = {"none": None, "b": secondary, "c": foreign}[block_name]
    target = {"none": primary, "b": secondary, "c": foreign}[block_name]
    item = InventoryItem(
        name="owner-of-cascade", owner=Owner(name="linked-insert")
    )
    await _call_in(block, lambda: item.insert(link_rule=WriteRules.WRITE))
    query = {"name": "linked-insert"}
    for database in (primary, secondary, foreign):
        found = await database[owners_col].count_documents(query)
        assert found == (1 if database is target else 0)


@pytest.mark.parametrize("block_name", ["none", "b"])
async def test_a_bulk_insert_goes_to_the_database_of_the_writer(
    three, block_name
):
    primary, secondary, foreign = three
    items_col = InventoryItem.beanie_model.collection_name
    block = {"none": None, "b": secondary}[block_name]
    target = primary if block is None else secondary
    item = InventoryItem(name="bulk-one")

    async def run() -> None:
        async with BulkWriter() as writer:
            await InventoryItem.insert_one(item, bulk_writer=writer)

    await _call_in(block, run)
    for database in (primary, secondary, foreign):
        found = await database[items_col].count_documents({"name": "bulk-one"})
        assert found == (1 if database is target else 0)


async def test_a_second_insert_of_a_document_is_refused_by_its_database(three):
    primary, secondary, _ = three
    async with Database(secondary):
        item = await InventoryItem(name="twice").insert()
    with pytest.raises(DuplicateKeyDriverError, match=r"duplicate|E11000"):
        await item.insert()
    assert (
        await primary[
            InventoryItem.beanie_model.collection_name
        ].count_documents({})
        == 0
    )


@pytest.mark.parametrize("call_in", ["no block", "block of B"])
async def test_a_bulk_cascade_replace_goes_to_the_database_of_the_owner(
    three, call_in
):
    primary, secondary, _ = three
    hooked_col = HookedRecord.beanie_model.collection_name
    notes_col = AuditNote.beanie_model.collection_name
    async with Database(secondary):
        hooked = await HookedRecord(name="bk").insert()
        holder = await RecordHolder(name="holder", record=hooked).insert()
        holder = await RecordHolder.get(holder.id, fetch_links=True)
    assert holder is not None
    assert isinstance(holder.record, HookedRecord)
    holder.record.name = "bk-next"
    async with Database(secondary):
        writer = BulkWriter()
    async with writer:
        await _call_in(
            None if call_in == "no block" else secondary,
            lambda: holder.replace(
                link_rule=WriteRules.WRITE, bulk_writer=writer
            ),
        )
    row = await secondary[hooked_col].find_one({"_id": hooked.id})
    assert row is not None
    assert row["name"] == "bk-next"
    assert await primary[hooked_col].count_documents({}) == 0
    query = {"text": "replaced-bk-next"}
    assert await primary[notes_col].count_documents(query) == 1
    assert await secondary[notes_col].count_documents(query) == 0


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_a_soft_delete_cascade_writes_in_the_owner_database_and_its_hook_runs_where_the_caller_is(
    three, where
):
    primary, secondary, _ = three
    soft_col = SoftRecord.beanie_model.collection_name
    holder_col = SoftHolder.beanie_model.collection_name
    notes_col = AuditNote.beanie_model.collection_name
    async with Database(secondary):
        soft = await SoftRecord(name="del").insert()
        holder = await SoftHolder(name="sh", soft=soft).insert()
        holder = await SoftHolder.get(holder.id, fetch_links=True)
    assert holder is not None
    await _call_in(
        None if where == "no block" else secondary,
        lambda: holder.delete(link_rule=DeleteRules.DELETE_LINKS),
    )
    for col_name in (soft_col, holder_col):
        row = await secondary[col_name].find_one({})
        assert row is not None
        assert row["_deleted_at"] is not None
    there, elsewhere = (
        (primary, secondary) if where == "no block" else (secondary, primary)
    )
    query = {"text": "deleted-del"}
    assert await there[notes_col].count_documents(query) == 1
    assert await elsewhere[notes_col].count_documents(query) == 0
    assert await primary[soft_col].count_documents({}) == 0


async def test_an_unbound_linked_document_of_a_delete_cascade_is_deleted_in_the_owner_database(
    three,
):
    primary, secondary, _ = three
    soft_col = SoftRecord.beanie_model.collection_name
    notes_col = AuditNote.beanie_model.collection_name
    async with Database(secondary):
        soft = await SoftRecord(name="unbound").insert()
        holder = await SoftHolder(name="sh", soft=soft).insert()
        holder = await SoftHolder.get(holder.id, fetch_links=True)
    assert holder is not None
    holder.soft = SoftRecord(id=soft.id, name="unbound")
    await holder.delete(link_rule=DeleteRules.DELETE_LINKS)
    row = await secondary[soft_col].find_one({"_id": soft.id})
    assert row is not None
    assert row["_deleted_at"] is not None
    assert await primary[soft_col].count_documents({}) == 0
    query = {"text": "deleted-unbound"}
    assert await primary[notes_col].count_documents(query) == 1
    assert await secondary[notes_col].count_documents(query) == 0


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_a_hard_delete_cascade_writes_in_the_owner_database_and_its_hook_runs_where_the_caller_is(
    three, where
):
    primary, secondary, _ = three
    hooked_col = HookedRecord.beanie_model.collection_name
    holder_col = RecordHolder.beanie_model.collection_name
    notes_col = AuditNote.beanie_model.collection_name
    async with Database(secondary):
        hooked = await HookedRecord(name="hd").insert()
        holder = await RecordHolder(name="holder", record=hooked).insert()
        holder = await RecordHolder.get(holder.id, fetch_links=True)
    assert holder is not None
    await _call_in(
        None if where == "no block" else secondary,
        lambda: holder.delete(link_rule=DeleteRules.DELETE_LINKS),
    )
    assert await secondary[hooked_col].count_documents({}) == 0
    assert await secondary[holder_col].count_documents({}) == 0
    there, elsewhere = (
        (primary, secondary) if where == "no block" else (secondary, primary)
    )
    query = {"text": "deleted-hd"}
    assert await there[notes_col].count_documents(query) == 1
    assert await elsewhere[notes_col].count_documents(query) == 0


@pytest.mark.parametrize("hard", [False, True])
async def test_a_delete_in_a_foreign_block_with_links_refuses_and_writes_nothing(
    three, hard
):
    _, secondary, foreign = three
    soft_col = SoftRecord.beanie_model.collection_name
    holder_col = SoftHolder.beanie_model.collection_name
    async with Database(secondary):
        soft = await SoftRecord(name="protected").insert()
        holder = await SoftHolder(name="sh", soft=soft).insert()
        holder = await SoftHolder.get(holder.id, fetch_links=True)
    assert holder is not None
    with pytest.raises(DatabaseMismatchError) as raised:
        await _call_in(
            foreign,
            lambda: holder.delete(
                link_rule=DeleteRules.DELETE_LINKS, hard=hard
            ),
        )
    assert secondary.name in str(raised.value)
    assert foreign.name in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint
    assert (
        await secondary[soft_col].count_documents(
            {"_deleted_at": {"$ne": None}}
        )
        == 0
    )
    assert await secondary[holder_col].count_documents({}) == 1


async def _tracked_in_secondary(
    secondary: Any, name: str = "tracked"
) -> TrackedRecord:
    async with Database(secondary):
        made = await TrackedRecord(name=name).insert()
        loaded = await TrackedRecord.get(made.id)
        assert loaded is not None
        return loaded


async def _note_count(database: Any, text: str) -> int:
    return await database[
        AuditNote.beanie_model.collection_name
    ].count_documents({"text": text})


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_save_changes_writes_the_row_of_the_document_and_its_hook_runs_in_the_block_of_the_caller(
    three, where
):
    primary, secondary, _ = three
    tracked_col = TrackedRecord.beanie_model.collection_name
    tracked = await _tracked_in_secondary(secondary, "sc")
    tracked.stock = 4
    block = None if where == "no block" else secondary
    await _call_in(block, tracked.save_changes)
    row = await secondary[tracked_col].find_one({"_id": tracked.id})
    assert row is not None
    assert row["stock"] == 4
    assert await primary[tracked_col].count_documents({}) == 0
    home = primary if where == "no block" else secondary
    assert await _note_count(home, "changes-sc") == 1


async def test_a_save_changes_of_a_document_that_changed_says_so_from_its_database(
    three,
):
    _, secondary, _ = three
    tracked = await _tracked_in_secondary(secondary)
    await secondary[TrackedRecord.beanie_model.collection_name].update_one(
        {"_id": tracked.id},
        {"$set": {revision_key_of(TrackedRecord): str(uuid4())}},
    )
    tracked.stock = 9
    with pytest.raises(RevisionConflictError) as raised:
        await tracked.save_changes()
    assert "revision" in str(raised.value).lower()
    assert "ignore_revision=True" in raised.value.beanie_hint


async def test_a_save_changes_with_nothing_changed_sends_nothing_in_any_block(
    three,
):
    _, secondary, foreign = three
    tracked_col = TrackedRecord.beanie_model.collection_name
    tracked = await _tracked_in_secondary(secondary)
    before = await secondary[tracked_col].find_one({"_id": tracked.id})
    for block in (None, secondary):
        assert await _call_in(block, tracked.save_changes) is None
    assert await secondary[tracked_col].find_one({"_id": tracked.id}) == before
    assert await foreign[tracked_col].count_documents({}) == 0


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_update_writes_the_row_of_the_document_and_its_hook_runs_in_the_block_of_the_caller(
    three, where
):
    primary, secondary, _ = three
    tracked_col = TrackedRecord.beanie_model.collection_name
    tracked = await _tracked_in_secondary(secondary, "up")
    block = None if where == "no block" else secondary
    await _call_in(block, lambda: tracked.update({"$set": {"stock": 6}}))
    row = await secondary[tracked_col].find_one({"_id": tracked.id})
    assert row is not None
    assert row["stock"] == 6
    assert await primary[tracked_col].count_documents({}) == 0
    home = primary if where == "no block" else secondary
    assert await _note_count(home, "updated-up") == 1


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_an_upsert_update_of_a_stored_document_does_not_insert_again(
    three, where
):
    primary, secondary, foreign = three
    tracked_col = TrackedRecord.beanie_model.collection_name
    tracked = await _tracked_in_secondary(secondary, "stored")
    inserted = await _note_count(secondary, "inserted-stored")
    block = None if where == "no block" else secondary
    await _call_in(
        block, lambda: tracked.update({"$set": {"stock": 3}}, upsert=True)
    )
    row = await secondary[tracked_col].find_one({"_id": tracked.id})
    assert row is not None
    assert row["stock"] == 3
    assert await _note_count(secondary, "inserted-stored") == inserted
    for database in (primary, foreign):
        assert await _note_count(database, "inserted-stored") == 0
        assert await database[tracked_col].count_documents({}) == 0


@pytest.mark.parametrize("where", ["no block", "block of B"])
async def test_an_upsert_update_of_a_new_document_goes_to_the_database_of_the_block(
    three, where
):
    primary, secondary, _ = three
    tracked_col = TrackedRecord.beanie_model.collection_name
    tracked = TrackedRecord(name="fresh")
    block = None if where == "no block" else secondary
    target = primary if where == "no block" else secondary
    other = secondary if where == "no block" else primary
    await _call_in(
        block, lambda: tracked.update({"$set": {"stock": 2}}, upsert=True)
    )
    row = await target[tracked_col].find_one({"_id": tracked.id})
    assert row is not None
    assert row["stock"] == 2
    assert await other[tracked_col].count_documents({}) == 0
    assert await _note_count(target, "inserted-fresh") == 1


async def test_an_upsert_update_in_a_block_of_another_database_is_refused(
    three,
):
    primary, secondary, foreign = three
    tracked_col = TrackedRecord.beanie_model.collection_name
    tracked = await _tracked_in_secondary(secondary, "refused")
    with pytest.raises(DatabaseMismatchError) as raised:
        await _call_in(
            foreign,
            lambda: tracked.update({"$set": {"stock": 1}}, upsert=True),
        )
    assert secondary.name in str(raised.value)
    assert foreign.name in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint
    row = await secondary[tracked_col].find_one({"_id": tracked.id})
    assert row is not None
    assert row["stock"] == 0
    for database in (primary, foreign):
        assert await database[tracked_col].count_documents({}) == 0


async def test_an_update_of_a_document_that_changed_says_so_from_its_database(
    three,
):
    _, secondary, _ = three
    tracked = await _tracked_in_secondary(secondary)
    await secondary[TrackedRecord.beanie_model.collection_name].update_one(
        {"_id": tracked.id},
        {"$set": {revision_key_of(TrackedRecord): str(uuid4())}},
    )
    with pytest.raises(RevisionConflictError) as raised:
        await tracked.update({"$set": {"stock": 1}})
    assert "revision" in str(raised.value).lower()
    assert "ignore_revision=True" in raised.value.beanie_hint


async def test_an_upsert_update_of_a_stored_document_runs_no_insert_hook(
    three,
):
    primary, secondary, _ = three
    tracked = await _tracked_in_secondary(secondary, "nohook")
    before = await _note_count(secondary, "inserting-nohook")
    await tracked.update({"$set": {"stock": 1}}, upsert=True)
    assert await _note_count(secondary, "inserting-nohook") == before
    assert await _note_count(primary, "inserting-nohook") == 0


async def test_save_changes_in_a_foreign_block_says_the_database_before_the_state(
    three,
):
    _, secondary, foreign = three
    async with Database(secondary):
        owner = await Owner(name="no-state").insert()
        owner = await Owner.get(owner.id)
    assert owner is not None
    with pytest.raises(DatabaseMismatchError) as raised:
        await _call_in(foreign, owner.save_changes)
    assert secondary.name in str(raised.value)
    assert foreign.name in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint


async def test_a_refused_save_changes_of_a_new_document_binds_it_to_nothing(
    three,
):
    _, secondary, foreign = three
    tracked_col = TrackedRecord.beanie_model.collection_name
    fresh = TrackedRecord(name="free")
    with pytest.raises(StateNotSavedError) as raised:
        await _call_in(secondary, fresh.save_changes)
    assert "state" in str(raised.value).lower()
    assert "save" in raised.value.beanie_hint.lower()
    await _call_in(foreign, fresh.insert)
    assert await foreign[tracked_col].count_documents({"_id": fresh.id}) == 1
    assert await secondary[tracked_col].count_documents({}) == 0


# ------------------------------------ AST tripwire: no ambient swap in methods


_ODM_ROOT = REPOSITORY / "beanie" / "_odm"
_CONTEXT_FILE = _ODM_ROOT / "database_context.py"
_AMBIENT_VARS = {"_current", "_callers"}
_ALLOWED_WRITERS = {
    "clear_database_state",
    "__enter__",
    "__exit__",
    "bound_database",
}


def _ast_parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {
        child: parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }


def _enclosing_function(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    while node in parents:
        node = parents[node]
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            return node.name
        if isinstance(node, ast.Lambda):
            return "<lambda>"
    return "<module>"


def _uses_outside_context_module() -> list[str]:
    found = []
    for path in _ODM_ROOT.rglob("*.py"):
        if path == _CONTEXT_FILE:
            continue
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Name):
                names = [node.id]
            elif isinstance(node, ast.ImportFrom | ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.Attribute) and isinstance(
                node.value, ast.Name
            ):
                if node.value.id in {"database_context", "dc", "context"}:
                    names = [node.attr]
            if _AMBIENT_VARS & set(names):
                found.append(f"{path.relative_to(_ODM_ROOT)}:{node.lineno}")
    return found


def _forbidden_uses_in_context_module() -> list[str]:
    tree = ast.parse(_CONTEXT_FILE.read_text("utf-8"))
    parents = _ast_parents(tree)
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Name) and node.id in _AMBIENT_VARS):
            continue
        parent = parents[node]
        method = (
            parent.attr
            if isinstance(parent, ast.Attribute) and parent.value is node
            else None
        )
        if method is None and isinstance(parent, ast.AnnAssign):
            continue
        if method not in {"get", "set", "reset"}:
            found.append(f"{node.id} used as a value at line {node.lineno}")
        elif (
            method != "get"
            and _enclosing_function(node, parents) not in _ALLOWED_WRITERS
        ):
            found.append(
                f"{node.id}.{method} in {_enclosing_function(node, parents)}"
                f" at line {node.lineno}"
            )
    return found


def test_only_blocks_put_a_database_in_the_ambient_variable():
    assert _forbidden_uses_in_context_module() == []


def test_no_other_module_names_the_ambient_variable():
    assert _uses_outside_context_module() == []


def test_the_tripwire_catches_swaps_and_aliases():
    swap = ast.parse("async def save(self):\n    _current.set(1)\n")
    parents = _ast_parents(swap)
    call = next(node for node in ast.walk(swap) if isinstance(node, ast.Call))
    assert _enclosing_function(call, parents) == "save"
    assert "save" not in _ALLOWED_WRITERS
    alias = ast.parse("holder = _current\nholder.set(1)\n")
    name = next(
        node
        for node in ast.walk(alias)
        if isinstance(node, ast.Name) and node.id == "_current"
    )
    assert not isinstance(_ast_parents(alias)[name], ast.Attribute)
