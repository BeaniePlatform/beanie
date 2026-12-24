import pytest

from beanie import init_beanie
from tests.queue.models import (
    AnotherSimpleTask,
    FailingTask,
    ScheduledTaskWithInterval,
    SimpleScheduledTask,
    SimpleTask,
    SimpleTaskWithLongProcessingTime,
    TaskWithAllOfDependency,
    TaskWithAnyOfDependency,
    TaskWithDirectDependency,
    TaskWithOptionalAllOfDependency,
    TaskWithOptionalAnyOfDependency,
    TaskWithOptionalDependency,
)


@pytest.fixture(autouse=True)
async def init(db):
    models = [
        SimpleTask,
        FailingTask,
        TaskWithDirectDependency,
        TaskWithAllOfDependency,
        TaskWithAnyOfDependency,
        TaskWithOptionalDependency,
        TaskWithOptionalAllOfDependency,
        TaskWithOptionalAnyOfDependency,
        SimpleScheduledTask,
        AnotherSimpleTask,
        SimpleTaskWithLongProcessingTime,
        ScheduledTaskWithInterval,
    ]
    await init_beanie(
        database=db,
        document_models=models,
    )

    yield None

    for model in models:
        await model.get_pymongo_collection().drop()
