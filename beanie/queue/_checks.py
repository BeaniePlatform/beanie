"""The numbers a queue, a worker and a runner are made with."""

from __future__ import annotations

from beanie.exceptions import UsageError


def check_sleep_time(value: object) -> None:
    """The seconds to wait on an empty queue: a number above zero. Zero would
    ask the database again at once, without a pause."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not value > 0
    ):
        raise UsageError(
            f"sleep_time is a number of seconds above 0, got {value!r}",
            hint="Write, for example, sleep_time=1 (one second between two "
            "looks at an empty queue).",
        )


def check_worker_count(value: object) -> None:
    """The number of worker processes: a whole number from 1."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise UsageError(
            f"worker_count is a whole number from 1, got {value!r}",
            hint="Write, for example, worker_count=2; with 0 no worker "
            "would start.",
        )
