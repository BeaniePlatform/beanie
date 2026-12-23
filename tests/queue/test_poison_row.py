"""Feature tests for queue resilience against corrupt (poison-pill) task rows."""

from __future__ import annotations

import asyncio
import logging
import threading
from datetime import timedelta

import pytest
from pydantic import Field

from beanie._time import utcnow
from beanie.fields import Link
from beanie.queue import (
    DependencyType,
    Priority,
    ScheduledTask,
    State,
    Task,
    Worker,
)
from tests.support.database import init

pytestmark = pytest.mark.feature


class CountJob(Task):
    number: int
    processed: bool = False

    async def run(self) -> None:
        self.processed = True
        await self.save()


class MailJob(Task):
    recipient: str
    sent: bool = False

    async def run(self) -> None:
        self.sent = True
        await self.save()


class ScheduledCountJob(ScheduledTask):
    number: int


class FetchJob(Task):
    url: str


class TransformJob(Task):
    number: int
    source: Link[FetchJob] | None = Field(
        default=None,
        json_schema_extra={"dependency_type": DependencyType.DIRECT},
    )


async def _wait_until(check, tries: int = 200) -> None:
    for _ in range(tries):
        if await check():
            return
        await asyncio.sleep(0.05)


async def test_pop_quarantines_corrupt_head_row_and_returns_next_valid_task(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with init(CountJob):
        collection = CountJob.get_pymongo_collection()
        older = utcnow() - timedelta(seconds=60)
        inserted = await collection.insert_one(
            {
                "state": State.CREATED.value,
                "priority": Priority.MEDIUM.value,
                "created_at": older,
                "number": "not-an-int",
            }
        )
        poison_id = inserted.inserted_id

        valid = CountJob(number=42)
        await valid.push()

        with caplog.at_level(logging.ERROR):
            popped = await CountJob.pop()

        assert isinstance(popped, CountJob)
        assert popped.id == valid.id
        assert popped.number == 42
        assert popped.state == State.RUNNING

        raw_poison = await collection.find_one({"_id": poison_id})
        assert raw_poison is not None
        assert raw_poison["state"] == State.FAILED.value
        assert any(
            str(poison_id) in record.getMessage() for record in caplog.records
        )


async def test_pop_quarantines_multiple_consecutive_poison_rows_at_head() -> (
    None
):
    """Multiple consecutive corrupt rows (wrong type + missing required field)
    are all marked FAILED in a loop until the next valid task is claimed."""
    async with init(CountJob):
        collection = CountJob.get_pymongo_collection()
        base = utcnow() - timedelta(seconds=120)
        poison_ids = []
        # 1. High-priority row with wrong field type
        res1 = await collection.insert_one(
            {
                "state": State.CREATED.value,
                "priority": Priority.HIGH.value,
                "created_at": base,
                "number": "bad-high",
            }
        )
        poison_ids.append(res1.inserted_id)
        # 2. Medium-priority row missing required `number` field entirely
        res2 = await collection.insert_one(
            {
                "state": State.CREATED.value,
                "priority": Priority.MEDIUM.value,
                "created_at": base + timedelta(seconds=10),
            }
        )
        poison_ids.append(res2.inserted_id)
        # 3. Another medium-priority row with wrong field type
        res3 = await collection.insert_one(
            {
                "state": State.CREATED.value,
                "priority": Priority.MEDIUM.value,
                "created_at": base + timedelta(seconds=20),
                "number": {"nested": "invalid"},
            }
        )
        poison_ids.append(res3.inserted_id)

        valid = CountJob(number=99)
        await valid.push()

        popped = await CountJob.pop()
        assert isinstance(popped, CountJob)
        assert popped.id == valid.id
        assert popped.number == 99
        assert popped.state == State.RUNNING

        for pid in poison_ids:
            raw = await collection.find_one({"_id": pid})
            assert raw is not None
            assert raw["state"] == State.FAILED.value


async def test_pop_marks_sole_corrupt_row_failed_and_returns_none() -> None:
    async with init(CountJob):
        collection = CountJob.get_pymongo_collection()
        inserted = await collection.insert_one(
            {
                "state": State.CREATED.value,
                "priority": Priority.HIGH.value,
                "created_at": utcnow(),
                "number": "seven",
            }
        )
        poison_id = inserted.inserted_id

        assert await CountJob.pop() is None
        raw_poison = await collection.find_one({"_id": poison_id})
        assert raw_poison is not None
        assert raw_poison["state"] == State.FAILED.value

        # Polling again sees an empty queue and does not crash.
        assert await CountJob.pop() is None


async def test_scheduled_task_pop_quarantines_corrupt_row_and_returns_next_valid_task() -> (
    None
):
    """ScheduledTask overrides pop() and delegates to take_next(), so poison
    quarantine must work in take_next() for due scheduled tasks too."""
    async with init(ScheduledCountJob):
        collection = ScheduledCountJob.get_pymongo_collection()
        due = utcnow() - timedelta(seconds=60)
        inserted = await collection.insert_one(
            {
                "state": State.CREATED.value,
                "priority": Priority.MEDIUM.value,
                "created_at": due,
                "run_at": due,
                "number": "not-an-int",
            }
        )
        poison_id = inserted.inserted_id

        valid = ScheduledCountJob(
            number=15, run_at=utcnow() - timedelta(seconds=10)
        )
        await valid.push()

        popped = await ScheduledCountJob.pop()
        assert isinstance(popped, ScheduledCountJob)
        assert popped.id == valid.id
        assert popped.number == 15
        assert popped.state == State.RUNNING

        raw_poison = await collection.find_one({"_id": poison_id})
        assert raw_poison is not None
        assert raw_poison["state"] == State.FAILED.value


async def test_worker_survives_poison_row_and_runs_all_valid_tasks_across_queues() -> (
    None
):
    async with init(CountJob, MailJob):
        collection = CountJob.get_pymongo_collection()
        older = utcnow() - timedelta(seconds=60)
        inserted = await collection.insert_one(
            {
                "state": State.CREATED.value,
                "priority": Priority.HIGH.value,
                "created_at": older,
                "number": "corrupt-payload",
            }
        )
        poison_id = inserted.inserted_id

        for idx in range(5):
            await CountJob(number=idx).push()
            await MailJob(recipient=f"user{idx}@example.com").push()

        stop = threading.Event()
        worker_a = Worker(
            [CountJob, MailJob], sleep_time=0.01, stop_event=stop
        )
        worker_b = Worker(
            [CountJob, MailJob], sleep_time=0.01, stop_event=stop
        )
        runners = asyncio.gather(worker_a.start(), worker_b.start())

        async def all_done() -> bool:
            counts_done = await CountJob.find(
                {"state": State.FINISHED.value}
            ).count()
            mails_done = await MailJob.find(
                {"state": State.FINISHED.value}
            ).count()
            return counts_done == 5 and mails_done == 5

        try:
            await _wait_until(all_done)
        finally:
            stop.set()

        await asyncio.wait_for(runners, timeout=5)

        raw_poison = await collection.find_one({"_id": poison_id})
        assert raw_poison is not None
        assert raw_poison["state"] == State.FAILED.value

        finished_counts = await CountJob.find(
            {"state": State.FINISHED.value}
        ).to_list()
        finished_mails = await MailJob.find(
            {"state": State.FINISHED.value}
        ).to_list()
        assert len(finished_counts) == 5
        assert all(job.processed for job in finished_counts)
        assert len(finished_mails) == 5
        assert all(job.sent for job in finished_mails)


async def test_pop_quarantines_corrupt_row_with_satisfied_dependency_link_and_returns_next_valid_task() -> (
    None
):
    """A corrupt task row carrying an actual satisfied Link[FetchJob] (and
    missing/invalid payload) is quarantined as FAILED and the next valid task
    is returned."""
    async with init(FetchJob, TransformJob):
        dep = FetchJob(url="https://example.com/data.csv")
        await dep.push()
        await dep.finish()

        collection = TransformJob.get_pymongo_collection()
        older = utcnow() - timedelta(seconds=60)
        inserted = await collection.insert_one(
            {
                "state": State.CREATED.value,
                "priority": Priority.MEDIUM.value,
                "created_at": older,
                "number": "bad-int",
                "source": dep.to_ref(),
            }
        )
        poison_id = inserted.inserted_id

        valid = TransformJob.model_validate({"number": 7, "source": dep})
        await valid.push()

        popped = await TransformJob.pop()
        assert isinstance(popped, TransformJob)
        assert popped.id == valid.id
        assert popped.number == 7
        assert popped.state == State.RUNNING

        raw_poison = await collection.find_one({"_id": poison_id})
        assert raw_poison is not None
        assert raw_poison["state"] == State.FAILED.value
