"""Contract checks for beanie.queue public exports, enums, and error hints."""

import asyncio
from enum import IntEnum, StrEnum

import pytest

import beanie.queue as queue_pkg
from beanie.exceptions import BeanieError, QueueStartedError, UsageError
from beanie.queue import (
    DependencyType,
    Priority,
    Queue,
    Runner,
    ScheduledTask,
    State,
    Task,
    Worker,
)
from tests.support.database import init
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract


class ContractJob(Task):
    label: str

    async def run(self) -> None:
        return None


class ContractNoRunJob(Task):
    label: str


def test_public_all_exports_and_module_attribution():
    expected = [
        "Task",
        "ScheduledTask",
        "Queue",
        "Worker",
        "Runner",
        "State",
        "Priority",
        "DependencyType",
    ]
    assert queue_pkg.__all__ == expected
    for name in expected:
        exported = getattr(queue_pkg, name)
        assert exported.__module__ == "beanie.queue"


def test_enums_expose_documented_values_and_types():
    assert issubclass(State, StrEnum)
    assert [member.value for member in State] == [
        "CREATED",
        "RUNNING",
        "FINISHED",
        "FAILED",
    ]

    assert issubclass(Priority, IntEnum)
    assert Priority.LOW == 1
    assert Priority.MEDIUM == 2
    assert Priority.HIGH == 3

    assert issubclass(DependencyType, StrEnum)
    assert [member.value for member in DependencyType] == [
        "ALL_OF",
        "ANY_OF",
        "DIRECT",
    ]


def test_error_contract_inherits_beanie_error_with_hints():
    assert issubclass(QueueStartedError, BeanieError)
    assert issubclass(QueueStartedError, RuntimeError)
    assert issubclass(UsageError, BeanieError)

    with pytest.raises(UsageError) as sleep_err:
        Queue(ContractJob, sleep_time=-1)
    assert "sleep_time" in str(sleep_err.value)
    assert "sleep_time=1" in (sleep_err.value.beanie_hint or "")

    with pytest.raises(UsageError) as count_err:
        Runner([ContractJob], worker_count=0)
    assert "worker_count" in str(count_err.value)
    assert "worker_count=2" in (count_err.value.beanie_hint or "")


async def test_queue_start_errors_carry_actionable_hints():
    async with init(ContractJob, ContractNoRunJob):
        with pytest.raises(UsageError) as no_run_err:
            await ContractNoRunJob.queue(sleep_time=0.01).start()
        assert "async def run(self)" in (no_run_err.value.beanie_hint or "")

        queue = ContractJob.queue(sleep_time=0.01)
        runner = asyncio.create_task(queue.start())
        await asyncio.sleep(0.05)
        with pytest.raises(QueueStartedError) as started_err:
            await queue.start()
        assert "already started" in str(started_err.value)
        assert "Call start() only once" in (
            started_err.value.beanie_hint or ""
        )
        queue.stop()
        await asyncio.wait_for(runner, timeout=5)
        assert Worker([ContractJob], sleep_time=0.01).task_classes == [
            ContractJob
        ]
        assert issubclass(ScheduledTask, Task)


def test_queue_docs_document_queue_started_error_for_double_start():
    text = (REPOSITORY / "docs" / "batteries" / "queue.md").read_text(
        encoding="utf8"
    )
    queue_section = text.split("\n## Queue\n", 1)[1].split("\n## ", 1)[0]
    assert (
        "cannot be started twice at once (`QueueStartedError`)"
        in queue_section
    )
    assert "`RuntimeError`" not in queue_section
