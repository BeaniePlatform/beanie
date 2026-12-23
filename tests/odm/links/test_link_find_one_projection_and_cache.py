"""A plain find_one asks the server for the projection of the view; a read
with fetch_links is answered from the query cache until `ignore_cache=True`
forces a read."""

import pytest
from pydantic import BaseModel
from pymongo import monitoring

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Mark(Document):
    text: str = ""

    class Settings:
        use_soft_delete = True


class Memo(Document):
    title: str = ""
    main: Link[Mark] | None = None

    class Settings:
        use_soft_delete = True


class MemoView(BaseModel):
    title: str = ""
    main: Link[Mark] | Mark | None = None


class Cached(Document):
    title: str = ""
    main: Link[Mark] | None = None

    class Settings:
        use_cache = True


class ReadLog(monitoring.CommandListener):
    """A real command listener of the driver: the reads of the database of
    the running test, with the projection of each `find`."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.projections: list[dict | None] = []
        self.reads = 0

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name != self.database:
            return
        if event.command_name in ("aggregate", "find"):
            self.reads += 1
        if event.command_name == "find":
            self.projections.append(event.command.get("projection"))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


log = ReadLog()
monitoring.register(log)


@pytest.fixture
async def database_with_memo():
    async with init(Mark, Memo) as database:
        log.database = database.name
        yield database


@pytest.fixture
async def database_with_cache():
    async with init(Mark, Cached) as database:
        log.database = database.name
        yield database


async def test_a_plain_find_one_asks_the_server_for_the_projection(
    database_with_memo,
):
    memo = await Memo(title="m").insert()
    log.projections.clear()

    await Memo.find_one(Memo.id == memo.id, projection_model=MemoView)

    assert log.projections == [{"title": 1, "main": 1}]


async def test_links_are_cached_by_the_ignore_cache_of_the_query(
    database_with_cache,
):
    mark = await Mark(text="one").insert()
    doc = await Cached(title="c", main=mark).insert()

    await Cached.get(doc.id, fetch_links=True)
    log.reads = 0
    again = await Cached.find_one(Cached.id == doc.id, fetch_links=True)
    cached_reads = log.reads
    await Cached.find_one(
        Cached.id == doc.id, fetch_links=True, ignore_cache=True
    )
    forced_reads = log.reads - cached_reads

    assert isinstance(again.main, Mark)
    assert cached_reads == 0
    assert forced_reads >= 1
