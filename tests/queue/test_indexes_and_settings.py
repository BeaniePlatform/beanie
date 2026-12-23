"""Task indexes (compound pop index + partial TTL) and Settings inheritance."""

import pytest

from beanie.exceptions import UsageError
from beanie.queue import ScheduledTask, State, Task
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature


class IndexedJob(Task):
    label: str = ""


class UninheritedSettingsJob(Task):
    label: str = ""

    class Settings:
        name = "queue_uninherited_job"


class UninheritedScheduledJob(ScheduledTask):
    label: str = ""

    class Settings:
        name = "queue_uninherited_scheduled"


class InheritingSettingsJob(Task):
    label: str = ""

    class Settings(Task.Settings):
        name = "queue_inheriting_job"


class NoSettingsJob(Task):
    label: str = ""


class GrandchildSettingsJob(InheritingSettingsJob):
    class Settings(InheritingSettingsJob.Settings):
        name = "queue_grandchild_job"


async def test_task_creates_compound_pop_index_and_partial_ttl_index():
    async with init(IndexedJob):
        indexes = await IndexedJob.get_pymongo_collection().index_information()

        keys = [info["key"] for info in indexes.values()]
        assert [("state", 1), ("priority", -1), ("created_at", 1)] in keys

        ttl_indexes = [
            info for info in indexes.values() if "expireAfterSeconds" in info
        ]
        assert len(ttl_indexes) == 1
        ttl = ttl_indexes[0]
        assert ttl["key"] == [("created_at", 1)]
        assert ttl["expireAfterSeconds"] == 86400

        for info in indexes.values():
            assert "expireAfterSeconds" not in [
                name for name, _ in info["key"]
            ]

        partial_states = ttl["partialFilterExpression"]["state"]["$in"]
        assert sorted(partial_states) == sorted(
            [State.FINISHED.value, State.FAILED.value]
        )
        assert State.CREATED.value not in partial_states
        assert State.RUNNING.value not in partial_states


@pytest.mark.parametrize(
    "model", [UninheritedSettingsJob, UninheritedScheduledJob]
)
async def test_settings_not_inheriting_task_settings_is_refused(model):
    async with scratch_database("queue_settings") as database:
        with pytest.raises(UsageError) as caught:
            await init_on(database, model)
        assert model.__name__ in str(caught.value)
        assert caught.value.beanie_hint == (
            f"Settings of {model.__name__} must inherit Task.Settings."
        )


async def test_inheriting_and_omitted_settings_are_accepted():
    async with init(
        InheritingSettingsJob, NoSettingsJob, GrandchildSettingsJob
    ):
        await InheritingSettingsJob(label="ok").push()
        await NoSettingsJob(label="ok").push()
        await GrandchildSettingsJob(label="ok").push()
        assert await InheritingSettingsJob.pop() is not None
        assert await NoSettingsJob.pop() is not None
        assert await GrandchildSettingsJob.pop() is not None
