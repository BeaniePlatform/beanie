import asyncio
from typing import TYPE_CHECKING

from beanie.queue._checks import check_sleep_time
from beanie.queue._queue import StopEvent

if TYPE_CHECKING:
    from beanie.queue._task import Task


class Worker:
    def __init__(
        self,
        task_classes: "list[type[Task]]",
        sleep_time: float = 1,
        stop_event: StopEvent | None = None,
    ):
        """
        :param task_classes: Task classes to run tasks from.
        :param sleep_time: Seconds to wait when a queue is empty.
        :param stop_event: Event that stops the worker when it is set.
        """
        check_sleep_time(sleep_time)
        self.task_classes = task_classes
        self.queues = [
            task.queue(sleep_time=sleep_time, stop_event=stop_event)
            for task in self.task_classes
        ]

    async def start(self) -> None:
        """Run the queues of all task classes side by side."""
        await asyncio.gather(*[queue.start() for queue in self.queues])

    def stop(self) -> None:
        """Signal every queue to stop after its running task. It returns at
        once and is not awaited."""
        for queue in self.queues:
            queue.stop()
