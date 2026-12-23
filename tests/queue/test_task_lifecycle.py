"""Task lifecycle: push, pop, priority ordering, concurrency, and final states."""

import asyncio

import pytest

from beanie.queue import Priority, State, Task
from tests.support.database import init

pytestmark = pytest.mark.feature


class PrintJob(Task):
    label: str


async def test_pushed_task_is_stored_as_created_with_medium_priority():
    async with init(PrintJob):
        job = PrintJob(label="invoice")
        await job.push()
        stored = await PrintJob.get(job.id)
        assert stored is not None
        assert stored.state == State.CREATED
        assert stored.priority == Priority.MEDIUM
        assert not await PrintJob.is_empty()


async def test_pop_claims_task_and_marks_it_running():
    async with init(PrintJob):
        await PrintJob(label="receipt").push()
        job = await PrintJob.pop()
        assert job is not None
        assert job.label == "receipt"
        assert job.state == State.RUNNING
        stored = await PrintJob.get(job.id)
        assert stored is not None
        assert stored.state == State.RUNNING
        assert await PrintJob.is_empty()


async def test_pop_on_empty_queue_returns_none():
    async with init(PrintJob):
        assert await PrintJob.pop() is None
        assert await PrintJob.is_empty()


async def test_pop_orders_higher_priority_first_then_oldest_first():
    async with init(PrintJob):
        await PrintJob(label="low", priority=Priority.LOW).push()
        await PrintJob(label="first-high", priority=Priority.HIGH).push()
        await asyncio.sleep(0.005)
        await PrintJob(label="second-high", priority=Priority.HIGH).push()
        await PrintJob(label="medium").push()
        order: list[str] = []
        while (job := await PrintJob.pop()) is not None:
            order.append(job.label)
        assert order == ["first-high", "second-high", "medium", "low"]


async def test_finish_and_fail_persist_terminal_states():
    async with init(PrintJob):
        await PrintJob(label="good").push()
        await PrintJob(label="bad").push()
        first = await PrintJob.pop()
        second = await PrintJob.pop()
        assert first is not None
        assert second is not None
        await first.finish()
        await second.fail()
        stored_first = await PrintJob.get(first.id)
        stored_second = await PrintJob.get(second.id)
        assert stored_first is not None
        assert stored_first.state == State.FINISHED
        assert stored_second is not None
        assert stored_second.state == State.FAILED


async def test_concurrent_consumers_never_pop_the_same_task():
    async with init(PrintJob):
        for idx in range(20):
            await PrintJob(label=f"item-{idx}").push()
        results = await asyncio.gather(*[PrintJob.pop() for _ in range(20)])
        ids = [job.id for job in results if job is not None]
        assert len(ids) == 20
        assert len(set(ids)) == 20


async def test_deleted_task_does_not_resurrect_on_finish(caplog):
    async with init(PrintJob):
        await PrintJob(label="ephemeral").push()
        job = await PrintJob.pop()
        assert job is not None
        await PrintJob.find_one({"_id": job.id}).delete()
        with caplog.at_level("WARNING", logger="beanie.queue._task"):
            await job.finish()
        assert await PrintJob.get(job.id) is None
        assert "removed or changed while running" in caplog.text


async def test_concurrent_field_update_is_preserved_by_fail():
    async with init(PrintJob):
        await PrintJob(label="before").push()
        job = await PrintJob.pop()
        assert job is not None
        await PrintJob.find_one({"_id": job.id}).update(
            {"$set": {"label": "updated-by-other"}}
        )
        await job.fail()
        stored = await PrintJob.get(job.id)
        assert stored is not None
        assert stored.state == State.FAILED
        assert stored.label == "updated-by-other"


async def test_already_final_task_is_not_overwritten_and_logs_warning(caplog):
    async with init(PrintJob):
        await PrintJob(label="settled").push()
        job = await PrintJob.pop()
        assert job is not None
        await PrintJob.find_one({"_id": job.id}).update(
            {"$set": {"state": State.FAILED.value}}
        )
        with caplog.at_level("WARNING", logger="beanie.queue._task"):
            await job.finish()
        stored = await PrintJob.get(job.id)
        assert stored is not None
        assert stored.state == State.FAILED
        assert "removed or changed while running" in caplog.text
