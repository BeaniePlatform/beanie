"""ScheduledTask: due time, ordering, repeating interval, and outage catch-up."""

from datetime import UTC, datetime, timedelta

import pytest

from beanie.queue import Priority, ScheduledTask, State
from tests.support.database import init, init_with_client_options

pytestmark = pytest.mark.feature


class CleanupJob(ScheduledTask):
    target: str


async def test_scheduled_task_waits_until_run_at_is_due():
    async with init(CleanupJob):
        future = datetime.now(UTC) + timedelta(hours=1)
        await CleanupJob(target="later", run_at=future).push()
        assert await CleanupJob.pop() is None
        await CleanupJob(target="now").push()
        job = await CleanupJob.pop()
        assert job is not None
        assert job.target == "now"


async def test_scheduled_task_runs_oldest_due_time_before_priority():
    async with init(CleanupJob):
        now = datetime.now(UTC)
        await CleanupJob(
            target="newer-high",
            run_at=now - timedelta(minutes=1),
            priority=Priority.HIGH,
        ).push()
        await CleanupJob(
            target="older-low",
            run_at=now - timedelta(minutes=5),
            priority=Priority.LOW,
        ).push()
        first = await CleanupJob.pop()
        second = await CleanupJob.pop()
        assert first is not None
        assert first.target == "older-low"
        assert second is not None
        assert second.target == "newer-high"


async def test_repeating_task_schedules_next_occurrence_with_fresh_metadata():
    async with init(CleanupJob):
        run_at = datetime.now(UTC) - timedelta(seconds=20)
        original_created = datetime.now(UTC) - timedelta(minutes=5)
        await CleanupJob(
            target="hourly-sweep",
            run_at=run_at,
            created_at=original_created,
            interval=60,
        ).push()
        taken = await CleanupJob.pop()
        assert taken is not None
        assert taken.state == State.RUNNING

        waiting = await CleanupJob.find(
            {"state": State.CREATED.value}
        ).to_list()
        assert len(waiting) == 1
        next_job = waiting[0]
        assert next_job.id != taken.id
        assert next_job.target == "hourly-sweep"
        assert next_job.interval == 60
        assert next_job.state == State.CREATED
        assert next_job.created_at.replace(tzinfo=UTC) > original_created
        gap = next_job.run_at.replace(tzinfo=UTC) - run_at
        assert abs(gap.total_seconds() - 60) < 0.05


async def test_repeating_task_after_long_outage_skips_missed_intervals():
    async with init(CleanupJob):
        now = datetime.now(UTC)
        run_at = now - timedelta(seconds=310)
        await CleanupJob(
            target="nightly-sync", run_at=run_at, interval=60
        ).push()
        taken = await CleanupJob.pop()
        assert taken is not None

        waiting = await CleanupJob.find(
            {"state": State.CREATED.value}
        ).to_list()
        assert len(waiting) == 1
        scheduled_for = waiting[0].run_at.replace(tzinfo=UTC)
        assert scheduled_for > now
        # 310s ago with 60s interval -> missed=5 -> next slot is run_at + 360s
        expected = run_at + timedelta(seconds=360)
        assert abs((scheduled_for - expected).total_seconds()) < 1.0


async def test_repeating_task_works_with_tz_aware_mongodb_client():
    async with init_with_client_options(
        CleanupJob, client_options={"tz_aware": "true"}
    ):
        run_at = datetime.now(UTC) - timedelta(seconds=10)
        await CleanupJob(target="tz-aware", run_at=run_at, interval=60).push()
        taken = await CleanupJob.pop()
        assert taken is not None
        assert taken.run_at.tzinfo is not None
        waiting = await CleanupJob.find(
            {"state": State.CREATED.value}
        ).to_list()
        assert len(waiting) == 1
        gap = waiting[0].run_at - run_at
        assert abs(gap.total_seconds() - 60) < 0.05
