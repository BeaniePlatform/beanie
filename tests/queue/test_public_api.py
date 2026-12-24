import pytest
from pydantic import Field, PydanticDeprecatedSince20

import beanie.queue
from beanie import Link, init_beanie
from beanie.queue.queue import Queue
from beanie.queue.runner import Runner
from beanie.queue.scheduled_task import ScheduledTask
from beanie.queue.task import DependencyType, Priority, State, Task
from beanie.queue.worker import Worker

# The released queue documents the dependency type as a Field keyword, which
# Pydantic 2 still accepts with a warning. Defined at import time, before any
# init_beanie call, as user models are.
with pytest.warns(PydanticDeprecatedSince20):
    KEYWORD_FIELD = Field(dependency_type=DependencyType.DIRECT)


class Parent(Task):
    s: str


class Child(Task):
    parent: Link[Parent] = KEYWORD_FIELD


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


@pytest.mark.filterwarnings(
    "ignore:datetime.datetime.utcnow:DeprecationWarning"
)
async def test_dependency_type_as_field_keyword(db):
    await init_beanie(database=db, document_models=[Parent, Child])
    try:
        parent = Parent(s="parent")
        await parent.push()
        await Child(parent=parent).push()
        assert await Child.pop() is None
        await parent.finish()
        assert (await Child.pop()).state == State.RUNNING
    finally:
        await Parent.get_pymongo_collection().drop()
        await Child.get_pymongo_collection().drop()
