"""`find(...).frame()` carries what the find query holds (docs/frame/reference.md
"From find to Frame"): the conditions first, then sort, skip and limit, and the
`fetch_links` lookups. The steps chained after `frame()` run on those rows."""

import pytest

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Tally(Document):
    """`increment` is the number i of the row."""

    increment: int


class Window(Document):
    width: int = 0
    height: int = 0


class Door(Document):
    size: int = 0
    window: Link[Window] | None = None


@pytest.fixture
async def database():
    async with init(Tally, Window, Door) as database:
        for number in range(10):
            await Tally(increment=number).insert()
        yield database


async def test_a_frame_carries_the_sort_skip_and_limit_of_its_find(database):
    frame = (
        Tally.find(Tally.increment >= 2)
        .sort("-increment")
        .skip(1)
        .limit(3)
        .frame()
    )
    assert frame.get_aggregation_pipeline() == [
        {"$match": {"increment": {"$gte": 2}}},
        {"$sort": {"increment": -1}},
        {"$skip": 1},
        {"$limit": 3},
    ]
    rows = await frame.to_list()
    assert [row["increment"] for row in rows] == [8, 7, 6]


async def test_steps_after_frame_run_on_the_rows_the_find_options_kept(
    database,
):
    rows = await (
        Tally.find()
        .sort("-increment")
        .limit(3)
        .frame()
        .sort("increment")
        .to_list()
    )
    assert [row["increment"] for row in rows] == [7, 8, 9]


def test_frame_without_find_options_is_unchanged(database):
    frame = Tally.find(Tally.increment >= 2).frame()
    assert frame.get_aggregation_pipeline() == [
        {"$match": {"increment": {"$gte": 2}}}
    ]


async def test_a_frame_carries_the_fetched_links_of_its_find(database):
    window = await Window(width=1, height=2).insert()
    await Door(size=5, window=window).insert()
    frame = Door.find(fetch_links=True).frame()
    rows = await frame.to_list()
    assert len(rows) == 1
    assert rows[0]["window"]["width"] == 1


async def test_fetched_links_work_with_a_filter_a_sort_and_a_limit(database):
    for number in (1, 2, 3):
        window = await Window(width=number, height=0).insert()
        await Door(size=number, window=window).insert()
    rows = await (
        Door.find(Door.window.width >= 2, fetch_links=True)
        .sort("-size")
        .limit(1)
        .frame()
        .to_list()
    )
    assert [row["size"] for row in rows] == [3]
    assert rows[0]["window"]["width"] == 3
