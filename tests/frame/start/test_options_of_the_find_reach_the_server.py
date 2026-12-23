"""The pymongo options of a Frame reach the `aggregate` command, and
`ignore_cache=True` reads past the cache of the model (docs/frame/reference.md
"From find to Frame")."""

from typing import Any

import pytest
from pymongo import monitoring

from beanie import Document
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature


class CachedNote(Document):
    name: str
    value: int = 0

    class Settings:
        use_cache = True


class AggregateLog(monitoring.CommandListener):
    """The `aggregate` commands the client sent."""

    def __init__(self) -> None:
        self.commands: list[dict[str, Any]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "aggregate":
            self.commands.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        return None

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        return None


@pytest.fixture
async def database():
    async with init(CachedNote) as database:
        yield database


async def test_ignore_cache_of_a_frame_reads_past_the_cache(database):
    await CachedNote(name="a", value=1).insert()

    def values(**options):
        return CachedNote.find().frame(**options).sort("name")

    first = await values().to_list()
    await CachedNote.get_pymongo_collection().update_many(
        {}, {"$set": {"value": 99}}
    )
    cached = await values().to_list()
    fresh = await values(ignore_cache=True).to_list()

    assert first[0]["value"] == 1
    assert cached[0]["value"] == 1  # served from the cache
    assert fresh[0]["value"] == 99  # the cache was not asked


async def test_a_frame_passes_the_pymongo_options_to_the_aggregate():
    log = AggregateLog()
    async with scratch_database("kwargs", listeners=[log]) as scratch:
        await init_on(scratch, CachedNote)
        await CachedNote.find().frame(comment="frame-options").to_list()
    assert [command.get("comment") for command in log.commands] == [
        "frame-options"
    ]
