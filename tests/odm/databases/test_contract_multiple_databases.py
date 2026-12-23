"""Contract tests for the promises, errors, and hints of docs/odm/multiple-databases.md.

Each test pins a documented promise or error contract from the multiple
databases guide: `add_database`, `use_database`, `get_pymongo_database` /
`get_pymongo_collection`, query and `BulkWriter` database binding, loaded
document ownership, new-document hook `remembered_database()`, link target
adoption, `is_same_database()` with `with_options()` and shared cache scope,
and `DatabaseRef` copy/pickle behavior.
"""

import asyncio
import copy
import pickle
from typing import Annotated

import pytest
from pymongo import ReadPreference, WriteConcern
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.actions import Insert, Save, after_event, before_event
from beanie.bulk import BulkWriter
from beanie.database import Database, DatabaseRef, add_database
from beanie.exceptions import (
    DatabaseMismatchError,
    InitError,
    UsageError,
)
from beanie.fields import Indexed, Link
from tests.support.database import (
    init_on,
    scratch_database,
    unique_database_name,
)

pytestmark = pytest.mark.contract


class ContractTag(Document):
    name: str


class ContractProduct(Document):
    sku: Annotated[str, Indexed(unique=True)]
    price: int = 0
    tag: Link[ContractTag] | None = None

    class Settings:
        use_cache = True


class HookProbe(Document):
    name: str
    before_seen: list[str | None] = []
    after_seen: list[str | None] = []

    @before_event(Insert, Save)
    async def record_before(self) -> None:
        db = self.remembered_database()
        self.before_seen.append(None if db is None else db.name)

    @after_event(Insert, Save)
    async def record_after(self) -> None:
        db = self.remembered_database()
        self.after_seen.append(None if db is None else db.name)


async def test_contract_add_database_prepares_indexes_and_keeps_default_database():
    async with scratch_database("ctr_main") as main_db:
        client = main_db.client
        tenant_db = client[unique_database_name("ctr_tenant")]
        try:
            await init_on(main_db, ContractTag, ContractProduct)
            await add_database(
                tenant_db, document_models=[ContractTag, ContractProduct]
            )

            assert ContractProduct.get_pymongo_database() is main_db
            async with Database(tenant_db):
                await ContractProduct(sku="SKU-1", price=10).insert()
                with pytest.raises(DuplicateKeyError):
                    await ContractProduct(sku="SKU-1", price=20).insert()

            assert await ContractProduct.find_all().to_list() == []
        finally:
            await client.drop_database(tenant_db.name)


async def test_contract_unprepared_database_refused_with_add_database_hint():
    async with scratch_database("ctr_prep") as main_db:
        client = main_db.client
        unprepared = client[unique_database_name("ctr_unprep")]
        try:
            await init_on(main_db, ContractTag, ContractProduct)
            async with Database(unprepared):
                with pytest.raises(DatabaseMismatchError) as raised:
                    await ContractProduct.find_all().to_list()
            message = str(raised.value)
            assert "ContractProduct" in message
            assert f"'{unprepared.name}'" in message
            assert "not prepared" in message
            assert "add_database" in raised.value.beanie_hint
            assert "init_beanie(databases=" in raised.value.beanie_hint
        finally:
            await client.drop_database(unprepared.name)


def test_contract_use_database_rejects_non_database_with_init_error_and_hint():
    with pytest.raises(InitError) as raised:
        Database(None)
    assert "AsyncDatabase" in str(raised.value)
    assert "NoneType" in str(raised.value)
    assert "AsyncDatabase" in raised.value.beanie_hint


async def test_contract_use_database_exit_in_another_task_raises_usage_error_with_hint(
    db,
):
    block = Database(db)
    entered = asyncio.Event()

    async def enter_in_child_task() -> None:
        block.__enter__()
        entered.set()
        await asyncio.sleep(0)

    task = asyncio.create_task(enter_in_child_task())
    await entered.wait()
    await task
    with pytest.raises(UsageError) as raised:
        block.__exit__(None, None, None)
    assert "another context" in str(raised.value)
    assert "same task" in raised.value.beanie_hint
    assert "test body" in raised.value.beanie_hint


async def test_contract_getter_precedence_argument_beats_block_beats_default():
    async with scratch_database("ctr_get_a") as default_db:
        client = default_db.client
        block_db = client[unique_database_name("ctr_get_b")]
        arg_db = client[unique_database_name("ctr_get_c")]
        try:
            await init_on(default_db, ContractTag, ContractProduct)
            await add_database(
                block_db, document_models=[ContractTag, ContractProduct]
            )
            await add_database(
                arg_db, document_models=[ContractTag, ContractProduct]
            )

            assert (
                ContractProduct.get_pymongo_database().name == default_db.name
            )
            async with Database(block_db):
                assert (
                    ContractProduct.get_pymongo_database().name
                    == block_db.name
                )
                assert (
                    ContractProduct.get_pymongo_collection().database.name
                    == block_db.name
                )
                assert (
                    ContractProduct.get_pymongo_database(arg_db).name
                    == arg_db.name
                )
                assert (
                    ContractProduct.get_pymongo_collection(
                        arg_db
                    ).database.name
                    == arg_db.name
                )
        finally:
            await client.drop_database(block_db.name)
            await client.drop_database(arg_db.name)


async def test_contract_loaded_document_refuses_save_in_foreign_block_with_hint():
    async with scratch_database("ctr_doc_a") as first:
        client = first.client
        second = client[unique_database_name("ctr_doc_b")]
        try:
            await init_on(first, ContractTag, ContractProduct)
            await add_database(
                second, document_models=[ContractTag, ContractProduct]
            )

            async with Database(second):
                product = await ContractProduct(sku="OWNED", price=5).insert()
                loaded = await ContractProduct.get(product.id)
                assert loaded is not None

            async with Database(first):
                with pytest.raises(DatabaseMismatchError) as raised:
                    await loaded.save()
            message = str(raised.value)
            assert "ContractProduct" in message
            assert f"'{second.name}'" in message
            assert f"'{first.name}'" in message
            assert "Build a new document" in raised.value.beanie_hint
            assert "leave the block" in raised.value.beanie_hint
        finally:
            await client.drop_database(second.name)


async def test_contract_bulk_writer_refuses_cross_database_operation_with_hint():
    async with scratch_database("ctr_bulk_a") as first:
        client = first.client
        second = client[unique_database_name("ctr_bulk_b")]
        try:
            await init_on(first, ContractTag, ContractProduct)
            await add_database(
                second, document_models=[ContractTag, ContractProduct]
            )

            async with Database(second):
                loaded = await ContractProduct(sku="BULK", price=1).insert()

            writer = BulkWriter()
            with pytest.raises(DatabaseMismatchError) as raised:
                await ContractProduct.insert_one(loaded, bulk_writer=writer)
            message = str(raised.value)
            assert "BulkWriter belongs" in message
            assert f"'{second.name}'" in message
            assert f"'{first.name}'" in message
            assert (
                "one BulkWriter for each database" in raised.value.beanie_hint
            )
        finally:
            await client.drop_database(second.name)


async def test_contract_new_document_hooks_see_none_remembered_database_until_write_finishes():
    """docs/odm/multiple-databases.md: a hook of a new document gets None from
    `remembered_database()` in `before_event` and `after_event` because the
    document remembers its database only after the whole insert/save finishes."""
    async with scratch_database("ctr_hook_a") as first:
        client = first.client
        second = client[unique_database_name("ctr_hook_b")]
        try:
            await init_on(first, HookProbe)
            await add_database(second, document_models=[HookProbe])

            fresh_insert = HookProbe(name="via-insert")
            assert fresh_insert.remembered_database() is None
            async with Database(second):
                await fresh_insert.insert()
            assert fresh_insert.before_seen == [None]
            assert fresh_insert.after_seen == [None]
            assert fresh_insert.remembered_database() is second

            fresh_save = HookProbe(name="via-save")
            async with Database(second):
                await fresh_save.save()
            assert fresh_save.before_seen == [None]
            assert fresh_save.after_seen == [None]
            assert fresh_save.remembered_database() is second

            # Once stored, subsequent saves see the remembered database in hooks.
            fresh_save.before_seen.clear()
            fresh_save.after_seen.clear()
            await fresh_save.save()
            assert fresh_save.before_seen == [second.name]
            assert fresh_save.after_seen == [second.name]
        finally:
            await client.drop_database(second.name)


async def test_contract_fetched_link_target_remembers_owner_database_for_writes():
    """docs/odm/multiple-databases.md: a fetched link target remembers the
    database of the document that held it, so writing it back updates that
    database even from outside its block."""
    async with scratch_database("ctr_link_a") as first:
        client = first.client
        second = client[unique_database_name("ctr_link_b")]
        try:
            await init_on(first, ContractTag, ContractProduct)
            await add_database(
                second, document_models=[ContractTag, ContractProduct]
            )

            async with Database(second):
                tag = await ContractTag(name="tenant-tag").insert()
                product = await ContractProduct(sku="LINKED", tag=tag).insert()
                loaded = await ContractProduct.get(product.id)
                assert loaded is not None

            async with Database(first):
                await loaded.fetch_all_links()

            assert isinstance(loaded.tag, ContractTag)
            assert loaded.tag.remembered_database() is second
            loaded.tag.name = "tenant-tag-updated"
            await loaded.tag.save()

            tags_col = ContractTag.beanie_model.collection_name
            stored = await second[tags_col].find_one({"_id": tag.id})
            assert stored is not None
            assert stored["name"] == "tenant-tag-updated"
            assert await first[tags_col].count_documents({}) == 0
        finally:
            await client.drop_database(second.name)


async def test_contract_with_options_is_same_database_and_shares_cache_scope():
    """docs/odm/multiple-databases.md: database options (`write_concern`,
    `read_preference`) are not part of database identity and share the same
    cache scope so a write through one clears what the other reads."""
    async with scratch_database("ctr_opts") as base_db:
        await init_on(base_db, ContractTag, ContractProduct)
        opted_db = base_db.with_options(
            write_concern=WriteConcern(w=1),
            read_preference=ReadPreference.PRIMARY,
        )
        await ContractProduct(sku="OPT-1", price=10).insert()
        # Prime cache on base_db
        initial = await ContractProduct.find_all().to_list()
        assert [item.sku for item in initial] == ["OPT-1"]

        async with Database(opted_db):
            query_opted = ContractProduct.find_all()
            assert query_opted.is_same_database(ContractProduct.find_all())
            assert initial[0].is_same_database(query_opted) is True
            # Writing through opted_db clears base_db's cache scope
            await ContractProduct(sku="OPT-2", price=20).insert()

        refreshed = await ContractProduct.find_all().to_list()
        assert sorted(item.sku for item in refreshed) == ["OPT-1", "OPT-2"]


async def test_contract_is_same_database_rejects_invalid_argument_with_hint():
    async with scratch_database("ctr_bad_arg") as database:
        await init_on(database, ContractTag, ContractProduct)
        product = ContractProduct(sku="BAD-ARG")
        with pytest.raises(UsageError) as raised:
            product.is_same_database(database)
        assert "document" in str(raised.value)
        assert "query" in str(raised.value)
        assert "Pass a document or a query." in raised.value.beanie_hint


def test_contract_database_ref_copy_and_pickle(db):
    ref = DatabaseRef(db)
    assert copy.copy(ref) is ref
    assert copy.deepcopy(ref) is ref
    assert pickle.loads(pickle.dumps(ref)) is None
