"""Runner lifecycle: start, double-start refusal, polling loop, SIGINT, and stop."""

import asyncio
import os
import signal
import threading

import pytest
from pymongo import AsyncMongoClient

from beanie.exceptions import QueueStartedError
from beanie.queue import Runner, Task
from tests.support.database import init_on, server_dsn, unique_database_name

pytestmark = pytest.mark.feature

DSN_VARIABLE = "BEANIE_TEST_QUEUE_DSN"
DATABASE_VARIABLE = "BEANIE_TEST_QUEUE_DATABASE"


class StandbyJob(Task):
    label: str

    async def run(self) -> None:
        return None


async def init_standby_worker() -> None:
    client: AsyncMongoClient = AsyncMongoClient(os.environ[DSN_VARIABLE])
    await init_on(client[os.environ[DATABASE_VARIABLE]], StandbyJob)


async def _drop_database(name: str) -> None:
    client: AsyncMongoClient = AsyncMongoClient(server_dsn())
    try:
        await client.drop_database(name)
    finally:
        await client.close()


def test_runner_start_refuses_double_start_and_stop_clears_workers(
    monkeypatch,
):
    db_name = unique_database_name("runner_lifecycle")
    monkeypatch.setenv(DSN_VARIABLE, server_dsn())
    monkeypatch.setenv(DATABASE_VARIABLE, db_name)

    runner = Runner(
        task_classes=[StandbyJob],
        worker_count=1,
        sleep_time=0.05,
        init=init_standby_worker,
    )
    runner.start(run_indefinitely=False)
    try:
        assert runner.check_status() is True
        assert len(runner.processes) == 1
        assert len(runner.stop_events) == 1
        with pytest.raises(QueueStartedError) as caught:
            runner.start(run_indefinitely=False)
        assert "running already" in str(caught.value)
        assert "Call stop() first" in (caught.value.beanie_hint or "")
    finally:
        runner.stop()
        asyncio.run(_drop_database(db_name))

    assert runner.check_status() is False
    assert runner.processes == []
    assert runner.stop_events == []


def test_runner_start_indefinitely_returns_when_workers_exit():
    runner = Runner(
        task_classes=[],
        worker_count=1,
        sleep_time=0.05,
        init=None,
    )
    runner.start(run_indefinitely=True)
    assert runner.check_status() is False
    runner.stop()


def test_runner_ctrl_c_interrupts_polling_loop_and_stops_workers(
    monkeypatch, caplog
):
    db_name = unique_database_name("runner_sigint")
    monkeypatch.setenv(DSN_VARIABLE, server_dsn())
    monkeypatch.setenv(DATABASE_VARIABLE, db_name)

    runner = Runner(
        task_classes=[StandbyJob],
        worker_count=1,
        sleep_time=0.05,
        init=init_standby_worker,
    )
    runner.start(run_indefinitely=False)
    timer = threading.Timer(0.2, lambda: signal.raise_signal(signal.SIGINT))
    try:
        assert runner.check_status() is True
        with caplog.at_level("INFO", logger="beanie.queue._runner"):
            timer.start()
            runner.infinite_status_check()
        alive_after = runner.check_status()
        processes_after = list(runner.processes)
        events_after = list(runner.stop_events)
    finally:
        timer.cancel()
        if runner.check_status():
            runner.stop()
        asyncio.run(_drop_database(db_name))

    assert alive_after is False
    assert processes_after == []
    assert events_after == []
    assert "Keyboard interrupt detected" in caplog.text
