import beanie.queue
from beanie.queue.queue import Queue
from beanie.queue.runner import Runner
from beanie.queue.scheduled_task import ScheduledTask
from beanie.queue.task import DependencyType, Priority, State, Task
from beanie.queue.worker import Worker


def test_public_names():
    assert beanie.queue.__all__ == [
        "Task",
        "Queue",
        "Worker",
        "Runner",
        "State",
        "Priority",
        "DependencyType",
    ]
    assert beanie.queue.Task is Task
    assert beanie.queue.Queue is Queue
    assert beanie.queue.Worker is Worker
    assert beanie.queue.Runner is Runner
    assert beanie.queue.State is State
    assert beanie.queue.Priority is Priority
    assert beanie.queue.DependencyType is DependencyType
    assert issubclass(ScheduledTask, Task)
