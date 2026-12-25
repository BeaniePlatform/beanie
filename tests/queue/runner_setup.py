"""Setup functions for Runner worker processes.

Worker processes import these, so they live at module level. Run as a module,
it starts a Runner whose setup fails and prints the worker's exit code:
``python -m tests.queue.runner_setup <start method>``.
"""

import asyncio
import multiprocessing
import sys

from pymongo import AsyncMongoClient

from beanie import init_beanie
from beanie.queue import Runner
from tests.conftest import Settings
from tests.queue.models import (
    AnotherSimpleTask,
    SimpleTask,
    SimpleTaskWithLongProcessingTime,
)


async def init_db():
    settings = Settings()
    client = AsyncMongoClient(settings.mongodb_dsn)
    await init_beanie(
        database=client[settings.mongodb_db_name],
        document_models=[
            SimpleTask,
            AnotherSimpleTask,
            SimpleTaskWithLongProcessingTime,
        ],
    )


async def failing_init():
    await asyncio.sleep(0)
    raise LookupError("no database for this worker")


if __name__ == "__main__":
    multiprocessing.set_start_method(sys.argv[1])
    runner = Runner([SimpleTask], init=failing_init)
    runner.start()
    print("exit codes:", [process.exitcode for process in runner.processes])
