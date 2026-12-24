from beanie.queue._queue import Queue
from beanie.queue._runner import Runner
from beanie.queue._scheduled_task import ScheduledTask
from beanie.queue._task import DependencyType, Priority, State, Task
from beanie.queue._worker import Worker

__all__ = [
    "Task",
    "ScheduledTask",
    "Queue",
    "Worker",
    "Runner",
    "State",
    "Priority",
    "DependencyType",
]


# The names of this package are defined in its private submodules (so the files
# stay small); they count as public by the package path, so `__module__` is the
# package, as in Pydantic. A test checks that each of these names is defined in
# a file of this package.
def _publish() -> None:
    namespace = globals()
    for name in __all__:
        value = namespace[name]
        if getattr(value, "__module__", "").startswith(__name__ + "._"):
            value.__module__ = __name__


_publish()
del _publish
