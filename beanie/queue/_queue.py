import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Protocol

from pymongo.errors import PyMongoError

from beanie.exceptions import QueueStartedError, UsageError
from beanie.queue._checks import check_sleep_time

if TYPE_CHECKING:
    from beanie.queue._task import Task

logger = logging.getLogger(__name__)

# A queue that sleeps for a long time still stops within this many seconds.
STOP_CHECK_STEP = 0.25


class StopEvent(Protocol):
    """Anything with `is_set()`: `threading.Event`, `multiprocessing.Event`."""

    def is_set(self) -> bool: ...


class Queue:
    def __init__(
        self,
        task_model: "type[Task]",
        sleep_time: float = 1,
        stop_event: StopEvent | None = None,
    ):
        """
        :param task_model: Task model class
        :param sleep_time: Seconds to wait when the queue is empty
        :param stop_event: Event that stops the queue when it is set. Any
            object with `is_set()` works, also `multiprocessing.Event`.
        """
        check_sleep_time(sleep_time)
        self.task_model = task_model
        self.sleep_time = sleep_time
        self.stop_event = stop_event
        self.started = False
        self._stopped = False

    def _must_stop(self) -> bool:
        return self._stopped or (
            self.stop_event is not None and self.stop_event.is_set()
        )

    def __aiter__(self):
        return self

    async def __anext__(self) -> "Task":
        while True:
            if self._must_stop():
                raise StopAsyncIteration
            try:
                task = await self.task_model.pop()
            except PyMongoError:
                # the database is away for a while: the worker waits and
                # asks again, it does not end
                logger.exception(
                    "pop() of %s failed; trying again in %s seconds",
                    self.task_model.__name__,
                    self.sleep_time,
                )
                task = None
            if task is not None:
                return task
            await self._sleep()

    async def _sleep(self) -> None:
        left = float(self.sleep_time)
        while left > 0 and not self._must_stop():
            step = min(left, STOP_CHECK_STEP)
            await asyncio.sleep(step)
            left -= step

    async def start(self) -> None:
        """
        Run the tasks one after another until `stop()` is called. A task
        that raises is marked FAILED and the error is logged.
        """
        if self.started:
            raise QueueStartedError(
                "Queue is already started",
                hint="Call start() only once; call stop() first to start it again.",
            )
        from beanie.queue._task import Task

        if self.task_model.run is Task.run:
            raise UsageError(
                f"{self.task_model.__name__} has no run(): a task that "
                "does nothing would be taken and marked FINISHED",
                hint=f"Write `async def run(self)` in {self.task_model.__name__}.",
            )
        self.started = True
        try:
            async for task in self:
                await self._handle(task)
        finally:
            self.started = False
            # the signal is used up by the run it ended (a stop() that came
            # before start() ends that start at once)
            self._stopped = False

    async def _handle(self, task: "Task") -> None:
        """Run one task and write its end. A database error of that write is
        logged and the worker goes on; the task stays RUNNING until a lease
        recovery mechanism handles stalled tasks."""
        try:
            await task.run()
            await self._write(task.finish, task, "finish")
        except Exception:
            logger.exception(
                "Task %s of %s failed", task.id, type(task).__name__
            )
            await self._write(task.fail, task, "fail")

    async def _write(
        self, write: Callable[[], Awaitable[None]], task: "Task", what: str
    ) -> None:
        try:
            await write()
        except PyMongoError:
            logger.exception(
                "%s() of task %s of %s failed; the task stays RUNNING",
                what,
                task.id,
                type(task).__name__,
            )

    def stop(self) -> None:
        """Stop the queue after the task that is running now. It is a signal:
        it returns at once and is not awaited."""
        self._stopped = True
