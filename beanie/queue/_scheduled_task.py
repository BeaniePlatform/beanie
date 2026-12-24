from datetime import UTC, datetime, timedelta
from typing import Self

from pydantic import Field

from beanie._odm.stored_keys import REVISION_FIELD
from beanie._time import utcnow
from beanie.queries import SortDirection
from beanie.queue._task import Task

# What a repeated task does not take over from the one it repeats.
NOT_COPIED = {"id", REVISION_FIELD, "created_at", "run_at", "state"}


class ScheduledTask(Task):
    """
    A task that is free to run only from `run_at`. With `interval` (seconds)
    it repeats: when one is taken, the next one is created.
    """

    run_at: datetime = Field(default_factory=utcnow)
    interval: int | None = Field(default=None, gt=0)

    @classmethod
    def pop_sort(cls) -> list[tuple[str, SortDirection]]:
        return [
            ("run_at", SortDirection.ASCENDING),
            ("priority", SortDirection.DESCENDING),
            ("created_at", SortDirection.ASCENDING),
        ]

    @classmethod
    async def pop(cls) -> Self | None:
        """
        Get the first task that is due, and make the next one if it repeats.
        """
        find_query = cls.make_find_query()
        find_query["$and"].append({"run_at": {"$lte": utcnow()}})
        task = await cls.take_next(find_query)
        if not isinstance(task, cls):
            return None
        if task.interval is not None:
            fields = {
                name: getattr(task, name)
                for name in cls.model_fields
                if name not in NOT_COPIED
            }
            # after a long stop the task runs once and then on its schedule,
            # not once for every interval that was missed:
            # the next run is the first time of the old schedule that is
            # still to come
            # (the database gives the time without a zone, it is UTC)
            last = task.run_at
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            step = timedelta(seconds=task.interval)
            missed = max(0, (utcnow() - last) // step)
            await cls(**fields, run_at=last + step * (missed + 1)).push()
        return task
