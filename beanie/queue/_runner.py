import asyncio
import logging
import multiprocessing
from collections.abc import Awaitable, Callable
from multiprocessing.synchronize import Event
from time import sleep
from typing import TYPE_CHECKING

from beanie.exceptions import QueueStartedError
from beanie.queue._checks import check_sleep_time, check_worker_count
from beanie.queue._worker import Worker

if TYPE_CHECKING:
    from beanie.queue._task import Task

logger = logging.getLogger(__name__)

# how long `stop()` waits for a worker before it ends the process
STOP_WAIT_SECONDS = 30.0


def run_worker(
    task_classes: "list[type[Task]]",
    sleep_time: float,
    stop_event: Event,
    init: Callable[[], Awaitable[None]] | None,
) -> None:
    """
    The body of a worker process: its own event loop, the optional `init`
    (it must call `init_beanie`: a new process has no connection), the worker.
    """

    async def main() -> None:
        if init is not None:
            await init()
        worker = Worker(
            task_classes, sleep_time=sleep_time, stop_event=stop_event
        )
        await worker.start()

    asyncio.run(main())


class Runner:
    def __init__(
        self,
        task_classes: "list[type[Task]]",
        worker_count: int = 1,
        sleep_time: float = 1,
        init: Callable[[], Awaitable[None]] | None = None,
    ):
        """
        Run workers in separate processes.

        :param task_classes: Task classes to run tasks from.
        :param worker_count: Number of processes.
        :param sleep_time: Seconds to wait when a queue is empty.
        :param init: An async function, defined at the top level of a module,
            that connects the process to the database (calls `init_beanie`).
            It runs once in every worker process before the worker starts.
        """
        check_worker_count(worker_count)
        check_sleep_time(sleep_time)
        self.task_classes = task_classes
        self.worker_count = worker_count
        self.sleep_time = sleep_time
        self.init = init
        self.processes: list[multiprocessing.Process] = []
        self.stop_events: list[Event] = []

    def start(self, *, run_indefinitely: bool = True) -> None:
        """
        Start the worker processes.

        :param run_indefinitely: Block until the workers have ended.
        """
        if any(process.is_alive() for process in self.processes):
            raise QueueStartedError(
                "the workers of this runner are running already",
                hint="Call stop() first, or make a new Runner.",
            )
        for _ in range(self.worker_count):
            stop_event = multiprocessing.Event()
            process = multiprocessing.Process(
                target=run_worker,
                args=(
                    self.task_classes,
                    self.sleep_time,
                    stop_event,
                    self.init,
                ),
            )
            process.start()
            logger.info("Started worker process %s", process.pid)
            self.processes.append(process)
            self.stop_events.append(stop_event)
        if run_indefinitely:
            self.infinite_status_check()

    def check_status(self) -> bool:
        """True while at least one worker process is alive."""
        return any(process.is_alive() for process in self.processes)

    def infinite_status_check(self) -> None:
        while True:
            try:
                if not self.check_status():
                    break
                sleep(1)
            except KeyboardInterrupt:
                logger.info("Keyboard interrupt detected")
                self.stop()
                break

    def stop(self) -> None:
        """Tell every worker to stop and wait for the processes to end."""
        logger.info("Stopping workers...")
        for stop_event in self.stop_events:
            stop_event.set()
        for process in self.processes:
            process.join(STOP_WAIT_SECONDS)
            if process.is_alive():
                logger.warning(
                    "Worker process %s did not stop, ending it", process.pid
                )
                process.terminate()
        self.processes = []
        self.stop_events = []
