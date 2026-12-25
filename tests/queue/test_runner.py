import asyncio
import multiprocessing
import subprocess
import sys
from pathlib import Path

import pytest

from beanie.queue import State
from beanie.queue.runner import Runner
from tests.queue.models import (
    AnotherSimpleTask,
    SimpleTask,
    SimpleTaskWithLongProcessingTime,
)
from tests.queue.runner_setup import init_db

pytestmark = pytest.mark.filterwarnings(
    "ignore:datetime.datetime.utcnow:DeprecationWarning",
    # Python 3.12+ warns about fork in a process that has threads
    "ignore:This process .* is multi-threaded:DeprecationWarning",
)

START_METHODS = [
    method
    for method in ("fork", "spawn", "forkserver")
    if method in multiprocessing.get_all_start_methods()
]


@pytest.fixture(params=START_METHODS)
def start_method(request):
    previous = multiprocessing.get_start_method(allow_none=True)
    multiprocessing.set_start_method(request.param, force=True)
    yield request.param
    multiprocessing.set_start_method(previous, force=True)


async def wait_finished(task_class, names, timeout):
    """Wait until the database holds a finished task for every name."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        found = await task_class.find({"state": State.FINISHED}).to_list()
        if sorted(task.s for task in found) == sorted(names):
            return
        assert asyncio.get_running_loop().time() < deadline, (
            f"finished in time: {[task.s for task in found]}, wanted {names}"
        )
        await asyncio.sleep(0.2)


@pytest.mark.asyncio
class TestRunner:
    async def test_runner_starts_and_stops_workers(self, start_method):
        await SimpleTask(s="task1").push()
        await AnotherSimpleTask(s="task2").push()

        runner = Runner(
            [SimpleTask, AnotherSimpleTask], worker_count=2, init=init_db
        )
        runner.start(run_indefinitely=False)
        try:
            await wait_finished(SimpleTask, ["TASK1"], timeout=30)
            await wait_finished(AnotherSimpleTask, ["TASK2"], timeout=30)
        finally:
            runner.stop()

        assert [process.exitcode for process in runner.processes] == [0, 0]

    async def test_runner_processes_tasks_in_parallel(self, start_method):
        for i in range(5):
            await SimpleTaskWithLongProcessingTime(s=f"task{i}").push()

        runner = Runner(
            [SimpleTaskWithLongProcessingTime], worker_count=5, init=init_db
        )
        runner.start(run_indefinitely=False)
        try:
            # one after another the five tasks would take 25 seconds
            await wait_finished(
                SimpleTaskWithLongProcessingTime,
                [f"TASK{i}" for i in range(5)],
                timeout=20,
            )
        finally:
            runner.stop()

    async def test_status_check(self, start_method):
        await SimpleTask(s="task1").push()

        runner = Runner([SimpleTask], worker_count=2, init=init_db)
        runner.start(run_indefinitely=False)
        try:
            await wait_finished(SimpleTask, ["TASK1"], timeout=30)
            assert runner.check_status() is True
        finally:
            runner.stop()

        assert runner.check_status() is False


@pytest.mark.parametrize("method", START_METHODS)
def test_failing_init_is_visible(method):
    result = subprocess.run(
        [sys.executable, "-m", "tests.queue.runner_setup", method],
        cwd=Path(__file__).parents[2],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert "Worker setup failed" in result.stderr
    assert "LookupError: no database for this worker" in result.stderr
    assert "exit codes: [1]" in result.stdout
