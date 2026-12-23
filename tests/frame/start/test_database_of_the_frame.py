"""A Frame runs in the database it was made in (docs/frame/index.md "Run it").

A Frame made inside `Database(other)` and run outside the block reads the
rows of `other`: the aggregation query it turns into takes the database of the
Frame, not the one that is active when it runs. The rows of the two databases
differ, so the rows that come back say which database was read."""

from collections.abc import AsyncIterator
from typing import Any

import pytest

from beanie import Document
from beanie.database import Database, add_database
from beanie.queries import Frame
from tests.support.database import init, scratch_database

pytestmark = pytest.mark.feature


class Reading(Document):
    level: int = 0


@pytest.fixture
async def databases() -> AsyncIterator[tuple[Any, Any]]:
    async with init(Reading) as main, scratch_database("other") as other:
        await add_database(other, document_models=[Reading])
        await Reading(level=1).insert()
        async with Database(other):
            await Reading(level=2).insert()
            await Reading(level=3).insert()
        yield main.database, other


async def test_a_frame_made_in_a_database_runs_there(databases):
    other = databases[1]
    async with Database(other):
        frame = Frame(Reading)
    rows = await frame.sort("level").to_list()
    assert [row["level"] for row in rows] == [2, 3]


async def test_a_frame_made_without_a_block_runs_in_the_default_database(
    databases,
):
    other = databases[1]
    frame = Frame(Reading)
    async with Database(other):
        rows = await frame.to_list()
    assert [row["level"] for row in rows] == [1]
