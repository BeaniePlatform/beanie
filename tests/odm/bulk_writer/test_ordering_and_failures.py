import pytest
from pymongo.errors import BulkWriteError

from beanie import Document
from beanie.bulk import BulkWriter
from tests.support.database import init

pytestmark = pytest.mark.feature


class LedgerEntry(Document):
    amount: int
    label: str = ""

    class Settings:
        use_state_management = True


async def test_unordered_writer_continues_past_duplicate_key_failure() -> None:
    async with init(LedgerEntry):
        for index in range(5):
            await LedgerEntry(amount=index, label=f"seed-{index}").insert()
        existing = await LedgerEntry(amount=50, label="existing").insert()

        survivor = await LedgerEntry.find_one(LedgerEntry.amount == 0)
        assert survivor is not None
        survivor.amount = 999

        async def run_unordered() -> None:
            async with BulkWriter(ordered=False) as writer:
                await LedgerEntry.insert_one(existing, bulk_writer=writer)
                await survivor.save_changes(bulk_writer=writer)

        with pytest.raises(BulkWriteError):
            await run_unordered()

        all_docs = await LedgerEntry.find_all().to_list()
        assert len(all_docs) == 6
        persisted_existing = await LedgerEntry.get(existing.id)
        assert persisted_existing is not None
        assert persisted_existing.label == "existing"
        assert (
            len(await LedgerEntry.find(LedgerEntry.amount == 999).to_list())
            == 1
        )


async def test_duplicate_id_insert_raises_bulk_write_error() -> None:
    async with init(LedgerEntry):
        existing = await LedgerEntry(amount=1, label="existing").insert()

        with pytest.raises(BulkWriteError):
            async with BulkWriter() as writer:
                await LedgerEntry.insert_one(existing, bulk_writer=writer)


async def test_ordered_writer_stops_at_first_failure() -> None:
    async with init(LedgerEntry):
        first = await LedgerEntry(amount=1, label="first").insert()

        async def run_ordered() -> None:
            async with BulkWriter(ordered=True) as writer:
                await LedgerEntry.insert_one(
                    LedgerEntry(id=first.id, amount=2, label="dup"),
                    bulk_writer=writer,
                )
                await LedgerEntry.insert_one(
                    LedgerEntry(amount=3, label="second"),
                    bulk_writer=writer,
                )

        with pytest.raises(BulkWriteError):
            await run_ordered()

        remaining = await LedgerEntry.find_all().to_list()
        assert len(remaining) == 1
        assert remaining[0].label == "first"


async def test_exception_inside_context_skips_commit_and_clears_queue() -> (
    None
):
    async with init(LedgerEntry):
        writer = BulkWriter()

        async def run_aborted() -> None:
            async with writer:
                await LedgerEntry.insert_one(
                    LedgerEntry(amount=1, label="unsent"), bulk_writer=writer
                )
                raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            await run_aborted()

        assert len(writer.operations) == 0
        assert await LedgerEntry.find_all().to_list() == []
