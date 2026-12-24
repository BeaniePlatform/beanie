import logging
from datetime import datetime
from enum import IntEnum, StrEnum
from typing import Any, Self

from pydantic import BaseModel, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from beanie import Document
from beanie._odm.utils.typing import get_extra_field_info
from beanie._time import utcnow
from beanie._wire import wire
from beanie.bulk import WriterResult
from beanie.exceptions import StoredDataError, UsageError
from beanie.queries import SortDirection, UpdateResponse
from beanie.queue._queue import Queue, StopEvent

logger = logging.getLogger(__name__)


class _TaskId(BaseModel):
    id: Any = Field(alias="_id")


@wire("queue", literals=True)
class State(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    FINISHED = "FINISHED"
    FAILED = "FAILED"


@wire("queue")
class Priority(IntEnum):
    LOW = 1
    MEDIUM = 2
    HIGH = 3


@wire("queue", literals=True)
class DependencyType(StrEnum):
    ALL_OF = "ALL_OF"
    ANY_OF = "ANY_OF"
    DIRECT = "DIRECT"


class Task(Document):
    """
    A unit of work kept in MongoDB. `push()` puts it in the queue, `pop()`
    takes the next free one and marks it RUNNING, `run()` is the work.
    """

    state: State = State.CREATED
    priority: Priority = Priority.MEDIUM
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        indexes = [
            [
                ("state", ASCENDING),
                ("priority", DESCENDING),
                ("created_at", ASCENDING),
            ],
            # A task that is done is removed 1 day after it was created. A
            # task that is waiting or running is never removed: the filter
            # keeps it out of the TTL index.
            IndexModel(
                [("created_at", ASCENDING)],
                expireAfterSeconds=86400,
                partialFilterExpression={
                    "state": {
                        "$in": [State.FINISHED.value, State.FAILED.value]
                    }
                },
            ),
        ]

    async def push(self) -> None:
        await self.save()

    @classmethod
    def dependency_fields(cls) -> dict[str, DependencyType]:
        """Fields marked with `dependency_type` in `json_schema_extra`."""
        found: dict[str, DependencyType] = {}
        for name, field in cls.model_fields.items():
            kind = get_extra_field_info(field, "dependency_type")
            if kind:
                found[name] = DependencyType(kind)
        return found

    @classmethod
    def make_find_query(cls) -> dict[str, Any]:
        queries: list[dict[str, Any]] = [{"state": State.CREATED.value}]
        for field, kind in cls.dependency_fields().items():
            queries.append(cls.make_dependency_query(field, kind))
        return {"$and": queries}

    @staticmethod
    def make_dependency_query(
        dependency_field: str, dependency_type: DependencyType
    ) -> dict[str, Any]:
        finished = State.FINISHED.value
        if dependency_type == DependencyType.ALL_OF:
            return {
                dependency_field: {
                    "$not": {"$elemMatch": {"state": {"$ne": finished}}}
                }
            }
        if dependency_type == DependencyType.ANY_OF:
            return {
                "$or": [
                    {dependency_field: {"$size": 0}},
                    {dependency_field: {"$elemMatch": {"state": finished}}},
                ]
            }
        return {
            "$or": [
                {dependency_field: None},
                {f"{dependency_field}.state": {"$eq": finished}},
            ]
        }

    @classmethod
    def pop_sort(cls) -> list[tuple[str, SortDirection]]:
        return [
            ("priority", SortDirection.DESCENDING),
            ("created_at", SortDirection.ASCENDING),
        ]

    @classmethod
    async def take_next(cls, find_query: dict[str, Any]) -> Self | None:
        """
        Take the first free task that matches the query: look up its `_id`
        without validating the full payload, then switch it CREATED to RUNNING
        in one atomic update. If another worker got there first, look again.
        If the claimed row cannot be decoded into `cls` (`StoredDataError`),
        log the error, mark that row FAILED, and continue to the next task.
        The links of the task are loaded for the look up, but the task that is
        returned is the result of the update: its links are not loaded (they
        are links, not documents).
        """
        while True:
            found = (
                await cls.find(
                    find_query,
                    fetch_links=True,
                    projection_model=_TaskId,
                )
                .sort(*cls.pop_sort())
                .first_or_none()
            )
            if found is None:
                return None
            try:
                task = await cls.find_one(
                    {"_id": found.id, "state": State.CREATED.value}
                ).update(
                    {"$set": {"state": State.RUNNING.value}},
                    response_type=UpdateResponse.NEW_DOCUMENT,
                )
            except StoredDataError:
                logger.exception(
                    "Task %s of %s cannot be decoded; marking FAILED",
                    found.id,
                    cls.__name__,
                )
                await cls.get_pymongo_collection().update_one(
                    {"_id": found.id, "state": State.RUNNING.value},
                    {"$set": {"state": State.FAILED.value}},
                )
                continue
            if isinstance(task, cls):
                return task

    @classmethod
    async def pop(cls) -> Self | None:
        """Get the first task from the queue, or None if there is none."""
        return await cls.take_next(cls.make_find_query())

    @classmethod
    async def is_empty(cls) -> bool:
        """Check if there are no tasks waiting in the queue."""
        return await cls.find_one({"state": State.CREATED.value}) is None

    @classmethod
    def queue(
        cls,
        sleep_time: float = 1,
        stop_event: StopEvent | None = None,
    ) -> Queue:
        """Get the queue iterator of this task model."""
        return Queue(cls, sleep_time=sleep_time, stop_event=stop_event)

    async def finish(self) -> None:
        """Mark the task as finished."""
        await self._end(State.FINISHED)

    async def fail(self) -> None:
        """Mark the task as failed."""
        await self._end(State.FAILED)

    async def _end(self, state: State) -> None:
        """Set the final state of a task that is not final yet, and nothing else:
        a task that was deleted or changed meanwhile is not written again
        and the fields that another process changed are kept."""
        self.state = state
        not_final = [State.CREATED.value, State.RUNNING.value]
        result = (
            await type(self)
            .find_one({"_id": self.id, "state": {"$in": not_final}})
            .update({"$set": {"state": state.value}})
        )
        if not isinstance(result, WriterResult) or result.matched_count == 0:
            logger.warning(
                "Task %s of %s was removed or changed while running; "
                "its state %s was not written",
                self.id,
                type(self).__name__,
                state.value,
            )

    async def run(self) -> None:
        """The work of the task. Override it."""
        raise UsageError(
            f"{type(self).__name__} has no run()",
            hint=f"Write `async def run(self)` in {type(self).__name__}.",
        )
