"""End-to-end Runner test with a real child worker process and MongoDB."""

import asyncio
import os

import pytest
from pymongo import AsyncMongoClient

from beanie.exceptions import QueueStartedError
from beanie.queue import Runner, State, Task
from tests.support.database import init, init_on, server_dsn

DSN_VARIABLE = "BEANIE_TEST_QUEUE_DSN"
DATABASE_VARIABLE = "BEANIE_TEST_QUEUE_DATABASE"


class ProcessJob(Task):
    label: str
    completed: bool = False

    async def run(self) -> None:
        self.completed = True
        await self.save()


async def init_worker_process() -> None:
    client: AsyncMongoClient = AsyncMongoClient(os.environ[DSN_VARIABLE])
    await init_on(client[os.environ[DATABASE_VARIABLE]], ProcessJob)


async def test_runner_processes_task_in_child_process_and_refuses_double_start(
    monkeypatch,
):
    async with init(ProcessJob) as database:
        monkeypatch.setenv(DSN_VARIABLE, server_dsn())
        monkeypatch.setenv(DATABASE_VARIABLE, database.name)

        job = ProcessJob(label="child-work")
        await job.push()

        runner = Runner(
            task_classes=[ProcessJob],
            worker_count=1,
            sleep_time=0.05,
            init=init_worker_process,
        )
        runner.start(run_indefinitely=False)
        try:
            assert runner.check_status() is True
            with pytest.raises(QueueStartedError) as caught:
                runner.start(run_indefinitely=False)
            assert "running already" in str(caught.value)
            assert "Call stop() first" in (caught.value.beanie_hint or "")

            for _ in range(300):
                await asyncio.sleep(0.1)
                stored = await ProcessJob.get(job.id)
                if stored is not None and stored.state == State.FINISHED:
                    break
        finally:
            await asyncio.to_thread(runner.stop)

        stored = await ProcessJob.get(job.id)
        assert stored is not None
        assert stored.state == State.FINISHED
        assert stored.completed is True
        assert runner.check_status() is False
