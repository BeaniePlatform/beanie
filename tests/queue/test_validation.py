"""Unit rules for queue parameter validation, query construction, and defaults."""

import pytest
from pydantic import ValidationError

from beanie.exceptions import UsageError
from beanie.queries import SortDirection
from beanie.queue import (
    DependencyType,
    Priority,
    Runner,
    ScheduledTask,
    State,
    Task,
    Worker,
)

pytestmark = pytest.mark.unit


class MailJob(Task):
    recipient: str


class ScheduledReport(ScheduledTask):
    report_name: str


@pytest.mark.parametrize("bad_sleep", [0, -1, -0.5, float("nan")])
def test_queue_refuses_non_positive_or_nan_sleep_time(bad_sleep):
    with pytest.raises(UsageError) as caught:
        MailJob.queue(sleep_time=bad_sleep)
    assert "sleep_time" in str(caught.value)
    assert "sleep_time=1" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize("bad_sleep", ["1", True, False, None])
def test_queue_refuses_non_numeric_or_bool_sleep_time(bad_sleep):
    with pytest.raises(UsageError, match="sleep_time") as caught:
        MailJob.queue(sleep_time=bad_sleep)
    assert "sleep_time=1" in (caught.value.beanie_hint or "")


def test_worker_refuses_invalid_sleep_time():
    with pytest.raises(UsageError, match="sleep_time") as caught:
        Worker([MailJob], sleep_time=0)
    assert "sleep_time=1" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize("bad_count", [0, -1, 1.5, True, "2"])
def test_runner_refuses_invalid_worker_count(bad_count):
    with pytest.raises(UsageError, match="worker_count") as caught:
        Runner([MailJob], worker_count=bad_count)
    assert "worker_count=2" in (caught.value.beanie_hint or "")


def test_runner_refuses_invalid_sleep_time():
    with pytest.raises(UsageError, match="sleep_time") as caught:
        Runner([MailJob], sleep_time=0)
    assert "sleep_time=1" in (caught.value.beanie_hint or "")


def test_valid_sleep_time_and_worker_count_are_accepted():
    queue = MailJob.queue(sleep_time=0.05)
    assert queue.sleep_time == 0.05
    worker = Worker([MailJob], sleep_time=0.25)
    assert len(worker.queues) == 1
    assert worker.queues[0].sleep_time == 0.25
    runner = Runner([MailJob], worker_count=2, sleep_time=0.5)
    assert runner.worker_count == 2
    assert runner.sleep_time == 0.5


async def test_default_task_run_raises_usage_error_with_hint():
    job = MailJob(recipient="user@example.com")
    with pytest.raises(UsageError) as caught:
        await job.run()
    assert "MailJob has no run()" in str(caught.value)
    assert "async def run(self)" in (caught.value.beanie_hint or "")


async def test_queue_start_refuses_task_without_run_override():
    queue = MailJob.queue(sleep_time=0.01)
    with pytest.raises(UsageError) as caught:
        await queue.start()
    assert "MailJob has no run()" in str(caught.value)
    assert "async def run(self)" in (caught.value.beanie_hint or "")
    assert queue.started is False


def test_task_pop_sort_orders_by_priority_desc_then_created_at_asc():
    assert MailJob.pop_sort() == [
        ("priority", SortDirection.DESCENDING),
        ("created_at", SortDirection.ASCENDING),
    ]


def test_scheduled_task_pop_sort_orders_by_run_at_then_priority_then_created():
    assert ScheduledReport.pop_sort() == [
        ("run_at", SortDirection.ASCENDING),
        ("priority", SortDirection.DESCENDING),
        ("created_at", SortDirection.ASCENDING),
    ]


@pytest.mark.parametrize("bad_interval", [0, -1, -60])
def test_scheduled_task_refuses_non_positive_interval(bad_interval):
    with pytest.raises(ValidationError) as caught:
        ScheduledReport(report_name="daily", interval=bad_interval)
    errors = caught.value.errors()
    assert len(errors) == 1
    assert errors[0]["loc"] == ("interval",)
    assert errors[0]["type"] == "greater_than"
    assert "greater than 0" in errors[0]["msg"]


def test_scheduled_task_accepts_none_and_positive_interval():
    assert ScheduledReport(report_name="once").interval is None
    assert ScheduledReport(report_name="once", interval=None).interval is None
    assert ScheduledReport(report_name="min", interval=1).interval == 1
    assert ScheduledReport(report_name="minute", interval=60).interval == 60


def test_make_dependency_query_shapes_for_all_dependency_types():
    finished = State.FINISHED.value
    assert MailJob.make_dependency_query("parts", DependencyType.ALL_OF) == {
        "parts": {"$not": {"$elemMatch": {"state": {"$ne": finished}}}}
    }
    assert MailJob.make_dependency_query("parts", DependencyType.ANY_OF) == {
        "$or": [
            {"parts": {"$size": 0}},
            {"parts": {"$elemMatch": {"state": finished}}},
        ]
    }
    assert MailJob.make_dependency_query("parent", DependencyType.DIRECT) == {
        "$or": [
            {"parent": None},
            {"parent.state": {"$eq": finished}},
        ]
    }


def test_task_defaults_and_enum_values():
    job = MailJob(recipient="a@example.com")
    assert job.state == State.CREATED
    assert job.priority == Priority.MEDIUM
    assert job.created_at.tzinfo is not None


def test_runner_idle_status_polling_and_stop_without_processes():
    runner = Runner([MailJob], worker_count=1, sleep_time=0.05)
    assert runner.check_status() is False
    runner.infinite_status_check()
    runner.stop()
    assert runner.processes == []
    assert runner.stop_events == []
