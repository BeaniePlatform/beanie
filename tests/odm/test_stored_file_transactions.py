"""Transaction safety tests for StoredFile cleanup on document writes and deletes.

GridFS is not transactional in MongoDB. Deleting GridFS bytes while
`session.in_transaction` is True destroys live committed bytes if the
transaction aborts or retries on a write conflict.
"""

from typing import Annotated, Any, cast

import pytest
from pydantic import Field
from pymongo import AsyncMongoClient
from pymongo.asynchronous.client_session import AsyncClientSession

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.fields import DeleteRules, FileRule, Link, StoredFile, WriteRules
from beanie.operators import Inc
from beanie.sync import run, stop
from tests.support.database import (
    init,
    init_on,
    require_replica_set,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Report(Document):
    title: str
    attachment: Annotated[StoredFile, FileRule(max_size=1_000_000)] = Field(
        default_factory=StoredFile
    )


class Folder(Document):
    name: str
    report: Link[Report]


class StatefulReport(Document):
    title: str
    attachment: Annotated[StoredFile, FileRule(max_size=1_000_000)] = Field(
        default_factory=StoredFile
    )

    class Settings:
        use_state_management = True


class SoftReport(Document):
    title: str
    attachment: Annotated[StoredFile, FileRule(max_size=1_000_000)] = Field(
        default_factory=StoredFile
    )

    class Settings:
        use_soft_delete = True


class LedgerCounter(Document):
    label: str
    total: int = 0


async def _gridfs_file_count(model: type[Document], file_id: Any) -> int:
    collection = model.get_pymongo_collection()
    files_collection = collection.database[f"{collection.name}_files.files"]
    return await files_collection.count_documents({"_id": file_id})


@pytest.mark.replica_set
async def test_delete_in_aborted_transaction_preserves_stored_file_bytes() -> (
    None
):
    async with init(Report) as env:
        await require_replica_set(env.client)
        report = await Report(title="quarterly").insert()
        await report.attachment.upload(
            b"original report bytes", filename="q1.txt"
        )
        await report.save()
        original_id = report.attachment.id
        assert original_id is not None

        async with env.client.start_session() as session:
            await session.start_transaction()
            await report.delete(session=session)
            assert await _gridfs_file_count(Report, original_id) == 1
            await session.abort_transaction()

        reloaded = await Report.get(report.id)
        assert reloaded is not None
        assert reloaded.attachment.id == original_id
        assert await reloaded.attachment.read() == b"original report bytes"


@pytest.mark.replica_set
async def test_delete_in_exception_rolled_back_transaction_preserves_stored_file_bytes() -> (
    None
):
    async with init(Report) as env:
        await require_replica_set(env.client)
        report = await Report(title="audit").insert()
        await report.attachment.upload(
            b"rollback delete bytes", filename="audit.txt"
        )
        await report.save()
        original_id = report.attachment.id
        assert original_id is not None

        async def _delete_then_fail() -> None:
            async with (
                env.client.start_session() as session,
                await session.start_transaction(),
            ):
                await report.delete(session=session)
                raise RuntimeError("abort")

        with pytest.raises(RuntimeError, match="abort"):
            await _delete_then_fail()

        reloaded = await Report.get(report.id)
        assert reloaded is not None
        assert reloaded.attachment.id == original_id
        assert await reloaded.attachment.read() == b"rollback delete bytes"


@pytest.mark.replica_set
async def test_save_replacing_file_in_aborted_transaction_preserves_original_bytes() -> (
    None
):
    async with init(Report) as env:
        await require_replica_set(env.client)
        report = await Report(title="draft").insert()
        await report.attachment.upload(b"version one", filename="v1.txt")
        await report.save()
        original_id = report.attachment.id
        assert original_id is not None

        async with env.client.start_session() as session:
            await session.start_transaction()
            await report.attachment.upload(b"version two", filename="v2.txt")
            await report.save(session=session)
            assert await _gridfs_file_count(Report, original_id) == 1
            await session.abort_transaction()

        reloaded = await Report.get(report.id)
        assert reloaded is not None
        assert reloaded.attachment.id == original_id
        assert await reloaded.attachment.read() == b"version one"


@pytest.mark.replica_set
async def test_replace_in_aborted_transaction_preserves_original_bytes() -> (
    None
):
    async with init(Report) as env:
        await require_replica_set(env.client)
        report = await Report(title="replaceable").insert()
        await report.attachment.upload(b"before replace", filename="v1.txt")
        await report.save()
        original_id = report.attachment.id
        assert original_id is not None

        async with env.client.start_session() as session:
            await session.start_transaction()
            await report.attachment.upload(b"after replace", filename="v2.txt")
            await report.replace(session=session)
            assert await _gridfs_file_count(Report, original_id) == 1
            await session.abort_transaction()

        reloaded = await Report.get(report.id)
        assert reloaded is not None
        assert reloaded.attachment.id == original_id
        assert await reloaded.attachment.read() == b"before replace"


@pytest.mark.replica_set
async def test_save_changes_in_aborted_transaction_preserves_original_bytes() -> (
    None
):
    async with init(StatefulReport) as env:
        await require_replica_set(env.client)
        report = await StatefulReport(title="stateful").insert()
        await report.attachment.upload(b"stateful v1", filename="v1.txt")
        await report.save()
        original_id = report.attachment.id
        assert original_id is not None

        async with env.client.start_session() as session:
            await session.start_transaction()
            await report.attachment.upload(b"stateful v2", filename="v2.txt")
            await report.save_changes(session=session)
            assert await _gridfs_file_count(StatefulReport, original_id) == 1
            await session.abort_transaction()

        reloaded = await StatefulReport.get(report.id)
        assert reloaded is not None
        assert reloaded.attachment.id == original_id
        assert await reloaded.attachment.read() == b"stateful v1"


@pytest.mark.replica_set
async def test_replace_many_in_aborted_transaction_preserves_original_bytes() -> (
    None
):
    async with init(Report) as env:
        await require_replica_set(env.client)
        first = await Report(title="batch-one").insert()
        await first.attachment.upload(b"batch one v1", filename="one-v1.txt")
        await first.save()
        first_original_id = first.attachment.id
        assert first_original_id is not None

        second = await Report(title="batch-two").insert()
        await second.attachment.upload(b"batch two v1", filename="two-v1.txt")
        await second.save()
        second_original_id = second.attachment.id
        assert second_original_id is not None

        async with env.client.start_session() as session:
            await session.start_transaction()
            await first.attachment.upload(
                b"batch one v2", filename="one-v2.txt"
            )
            await second.attachment.upload(
                b"batch two v2", filename="two-v2.txt"
            )
            await Report.replace_many([first, second], session=session)
            assert await _gridfs_file_count(Report, first_original_id) == 1
            assert await _gridfs_file_count(Report, second_original_id) == 1
            await session.abort_transaction()

        reloaded_first = await Report.get(first.id)
        assert reloaded_first is not None
        assert reloaded_first.attachment.id == first_original_id
        assert await reloaded_first.attachment.read() == b"batch one v1"

        reloaded_second = await Report.get(second.id)
        assert reloaded_second is not None
        assert reloaded_second.attachment.id == second_original_id
        assert await reloaded_second.attachment.read() == b"batch two v1"


@pytest.mark.replica_set
async def test_soft_delete_hard_delete_in_aborted_transaction_preserves_stored_file_bytes() -> (
    None
):
    async with init(SoftReport) as env:
        await require_replica_set(env.client)
        report = await SoftReport(title="soft-hard").insert()
        await report.attachment.upload(
            b"hard delete bytes", filename="hard.txt"
        )
        await report.save()
        original_id = report.attachment.id
        assert original_id is not None

        async with env.client.start_session() as session:
            await session.start_transaction()
            await report.delete(session=session, hard=True)
            assert await _gridfs_file_count(SoftReport, original_id) == 1
            await session.abort_transaction()

        reloaded = await SoftReport.get(report.id)
        assert reloaded is not None
        assert reloaded.attachment.id == original_id
        assert await reloaded.attachment.read() == b"hard delete bytes"


@pytest.mark.replica_set
async def test_linked_cascade_save_and_delete_in_aborted_transaction_preserve_stored_file_bytes() -> (
    None
):
    async with init(Report, Folder) as env:
        await require_replica_set(env.client)
        report = await Report(title="linked").insert()
        await report.attachment.upload(
            b"linked original", filename="linked.txt"
        )
        await report.save()
        original_id = report.attachment.id
        assert original_id is not None

        folder = await Folder(
            name="archive", report=cast(Link[Report], report)
        ).insert()

        async with env.client.start_session() as session:
            await session.start_transaction()
            await report.attachment.upload(
                b"linked replaced", filename="linked-v2.txt"
            )
            await folder.save(link_rule=WriteRules.WRITE, session=session)
            assert await _gridfs_file_count(Report, original_id) == 1
            await session.abort_transaction()

        reloaded_after_save = await Report.get(report.id)
        assert reloaded_after_save is not None
        assert reloaded_after_save.attachment.id == original_id
        assert (
            await reloaded_after_save.attachment.read() == b"linked original"
        )

        folder_loaded = await Folder.get(folder.id, fetch_links=True)
        assert folder_loaded is not None
        async with env.client.start_session() as session:
            await session.start_transaction()
            await folder_loaded.delete(
                link_rule=DeleteRules.DELETE_LINKS, session=session
            )
            assert await _gridfs_file_count(Report, original_id) == 1
            await session.abort_transaction()

        reloaded_after_delete = await Report.get(report.id)
        assert reloaded_after_delete is not None
        assert reloaded_after_delete.attachment.id == original_id
        assert (
            await reloaded_after_delete.attachment.read() == b"linked original"
        )


@pytest.mark.replica_set
async def test_bulk_writer_in_aborted_transaction_preserves_stored_file_bytes() -> (
    None
):
    async with init(Report) as env:
        await require_replica_set(env.client)
        to_delete = await Report(title="bulk-delete").insert()
        await to_delete.attachment.upload(
            b"bulk delete bytes", filename="del.txt"
        )
        await to_delete.save()
        delete_file_id = to_delete.attachment.id
        assert delete_file_id is not None

        to_replace = await Report(title="bulk-replace").insert()
        await to_replace.attachment.upload(
            b"bulk replace v1", filename="v1.txt"
        )
        await to_replace.save()
        replace_file_id = to_replace.attachment.id
        assert replace_file_id is not None

        async with env.client.start_session() as session:
            await session.start_transaction()
            async with BulkWriter(session=session) as writer:
                await to_delete.delete(bulk_writer=writer)
                await to_replace.attachment.upload(
                    b"bulk replace v2", filename="v2.txt"
                )
                await to_replace.save(bulk_writer=writer)
            assert await _gridfs_file_count(Report, delete_file_id) == 1
            assert await _gridfs_file_count(Report, replace_file_id) == 1
            await session.abort_transaction()

        reloaded_deleted = await Report.get(to_delete.id)
        assert reloaded_deleted is not None
        assert reloaded_deleted.attachment.id == delete_file_id
        assert await reloaded_deleted.attachment.read() == b"bulk delete bytes"

        reloaded_replaced = await Report.get(to_replace.id)
        assert reloaded_replaced is not None
        assert reloaded_replaced.attachment.id == replace_file_id
        assert await reloaded_replaced.attachment.read() == b"bulk replace v1"


@pytest.mark.replica_set
async def test_write_conflict_retry_delete_in_with_transaction_preserves_stored_file_bytes() -> (
    None
):
    async with init(Report, LedgerCounter) as env:
        await require_replica_set(env.client)
        report = await Report(title="conflict-delete").insert()
        await report.attachment.upload(
            b"conflict survivor", filename="survivor.txt"
        )
        await report.save()
        original_id = report.attachment.id
        assert original_id is not None

        counter = await LedgerCounter(label="shared", total=0).insert()
        attempts = 0

        async def callback(session: AsyncClientSession) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                await report.delete(session=session)
                await LedgerCounter.find_one({"_id": counter.id}).update(
                    Inc({LedgerCounter.total: 1})
                )
                await LedgerCounter.find_one(
                    {"_id": counter.id}, session=session
                ).update(Inc({LedgerCounter.total: 10}), session=session)
            else:
                await LedgerCounter.find_one(
                    {"_id": counter.id}, session=session
                ).update(Inc({LedgerCounter.total: 10}), session=session)

        async with env.client.start_session() as session:
            await session.with_transaction(callback)

        assert attempts == 2
        updated_counter = await LedgerCounter.get(counter.id)
        assert updated_counter is not None
        assert updated_counter.total == 11

        reloaded = await Report.get(report.id)
        assert reloaded is not None
        assert reloaded.attachment.id == original_id
        assert await reloaded.attachment.read() == b"conflict survivor"


@pytest.mark.replica_set
async def test_write_conflict_retry_save_replace_in_with_transaction_preserves_original_bytes() -> (
    None
):
    async with init(Report, LedgerCounter) as env:
        await require_replica_set(env.client)
        report = await Report(title="conflict-save").insert()
        await report.attachment.upload(
            b"replace conflict v1", filename="v1.txt"
        )
        await report.save()
        original_id = report.attachment.id
        assert original_id is not None

        counter = await LedgerCounter(label="shared-save", total=0).insert()
        attempts = 0

        async def callback(session: AsyncClientSession) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                await report.attachment.upload(
                    b"replace conflict v2", filename="v2.txt"
                )
                await report.save(session=session)
                await LedgerCounter.find_one({"_id": counter.id}).update(
                    Inc({LedgerCounter.total: 1})
                )
                await LedgerCounter.find_one(
                    {"_id": counter.id}, session=session
                ).update(Inc({LedgerCounter.total: 10}), session=session)
            else:
                await LedgerCounter.find_one(
                    {"_id": counter.id}, session=session
                ).update(Inc({LedgerCounter.total: 10}), session=session)

        async with env.client.start_session() as session:
            await session.with_transaction(callback)

        assert attempts == 2
        updated_counter = await LedgerCounter.get(counter.id)
        assert updated_counter is not None
        assert updated_counter.total == 11

        reloaded = await Report.get(report.id)
        assert reloaded is not None
        assert reloaded.attachment.id == original_id
        assert await reloaded.attachment.read() == b"replace conflict v1"


@pytest.mark.replica_set
async def test_committed_transaction_delete_and_save_succeed() -> None:
    async with init(Report) as env:
        await require_replica_set(env.client)
        to_delete = await Report(title="commit-delete").insert()
        await to_delete.attachment.upload(
            b"gone after commit", filename="old-del.txt"
        )
        await to_delete.save()
        deleted_old_id = to_delete.attachment.id
        assert deleted_old_id is not None

        to_update = await Report(title="commit-update").insert()
        await to_update.attachment.upload(
            b"old after commit", filename="old.txt"
        )
        await to_update.save()
        updated_old_id = to_update.attachment.id
        assert updated_old_id is not None

        async with (
            env.client.start_session() as session,
            await session.start_transaction(),
        ):
            await to_delete.delete(session=session)
            await to_update.attachment.upload(
                b"new after commit", filename="new.txt"
            )
            await to_update.save(session=session)
            assert await _gridfs_file_count(Report, deleted_old_id) == 1
            assert await _gridfs_file_count(Report, updated_old_id) == 1

        assert await Report.get(to_delete.id) is None
        updated = await Report.get(to_update.id)
        assert updated is not None
        assert await updated.attachment.read() == b"new after commit"


async def test_outside_transaction_save_and_delete_still_clean_up_gridfs() -> (
    None
):
    async with init(Report) as env:
        report = await Report(title="eager").insert()
        await report.attachment.upload(b"first", filename="first.txt")
        await report.save()
        first_id = report.attachment.id
        assert first_id is not None

        # Replacing with session=None eagerly removes the old GridFS file.
        await report.attachment.upload(b"second", filename="second.txt")
        await report.save()
        second_id = report.attachment.id
        assert second_id is not None
        assert await _gridfs_file_count(Report, first_id) == 0
        assert await _gridfs_file_count(Report, second_id) == 1

        # Replacing and deleting with a session NOT in a transaction still
        # cleans up GridFS eagerly, both directly and through BulkWriter.
        async with env.client.start_session() as session:
            assert not session.in_transaction
            await report.attachment.upload(b"third", filename="third.txt")
            await report.save(session=session)
            third_id = report.attachment.id
            assert third_id is not None
            assert await _gridfs_file_count(Report, second_id) == 0
            assert await _gridfs_file_count(Report, third_id) == 1

            async with BulkWriter(session=session) as writer:
                await report.attachment.upload(
                    b"fourth", filename="fourth.txt"
                )
                await report.save(bulk_writer=writer)
            fourth_id = report.attachment.id
            assert fourth_id is not None
            assert await _gridfs_file_count(Report, third_id) == 0
            assert await _gridfs_file_count(Report, fourth_id) == 1

            async with BulkWriter(session=session) as writer:
                await report.delete(bulk_writer=writer)
            assert await _gridfs_file_count(Report, fourth_id) == 0

            other = await Report(title="eager-direct-delete").insert()
            await other.attachment.upload(b"fifth", filename="fifth.txt")
            await other.save(session=session)
            fifth_id = other.attachment.id
            assert fifth_id is not None
            await other.delete(session=session)
            assert await _gridfs_file_count(Report, fifth_id) == 0


@pytest.mark.replica_set
def test_sync_bridge_aborted_transaction_preserves_stored_file_bytes() -> None:
    db_name = unique_database_name("sync_stored_file_tx")
    client: AsyncMongoClient[Any] | None = None

    async def _connect() -> AsyncMongoClient[Any]:
        conn: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
        await require_replica_set(conn)
        await init_on(conn[db_name], Report)
        return conn

    async def _abort_replace(conn: AsyncMongoClient[Any], doc: Report) -> None:
        async with conn.start_session() as session:
            await session.start_transaction()
            await doc.attachment.upload(b"sync v2", filename="v2.txt")
            await doc.save(session=session)
            await session.abort_transaction()

    async def _abort_delete(conn: AsyncMongoClient[Any], doc: Report) -> None:
        async with conn.start_session() as session:
            await session.start_transaction()
            await doc.delete(session=session)
            await session.abort_transaction()

    try:
        client = run(_connect())
        report = run(Report(title="sync-doc").insert())
        run(report.attachment.upload(b"sync original", filename="v1.txt"))
        run(report.save())
        original_id = report.attachment.id
        assert original_id is not None

        run(_abort_replace(client, report))
        after_replace_abort = run(Report.get(report.id))
        assert after_replace_abort is not None
        assert after_replace_abort.attachment.id == original_id
        assert run(after_replace_abort.attachment.read()) == b"sync original"

        run(_abort_delete(client, after_replace_abort))
        after_delete_abort = run(Report.get(report.id))
        assert after_delete_abort is not None
        assert after_delete_abort.attachment.id == original_id
        assert run(after_delete_abort.attachment.read()) == b"sync original"
    finally:
        if client is not None:
            try:
                run(client.drop_database(db_name))
            finally:
                run(client.close())
                stop()
