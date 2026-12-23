"""`paginate()` at the end of a query is a later `skip` and `limit`, and the
last call wins, in every mode: the window of the page replaces the skip and
the limit that the query had, `total` counts all the rows the query matches,
and nothing is refused. It is the same rule as
`find().skip(3).limit(5).skip(1)`, where the last skip wins."""

import pytest

from beanie import Document
from beanie.exceptions import AnchorNotFoundError
from beanie.fields import PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Entry(Document):
    rank: int


@pytest.fixture
async def database():
    async with init(Entry) as database:
        for rank in range(10):
            await Entry(rank=rank).insert()
        yield database


def ranks(page) -> list[int]:
    return [row.rank for row in page.items]


def with_window():
    """A query that has its own skip and limit: the rows 3 to 7."""
    return Entry.find(skip=3, limit=5).sort("rank")


async def test_the_query_alone_reads_its_own_window(database):
    assert [r.rank for r in await with_window().to_list()] == [3, 4, 5, 6, 7]


async def test_offset_mode_takes_the_window_of_the_page(database):
    page = await with_window().paginate(limit=2)

    assert ranks(page) == [0, 1]
    assert page.total == 10
    assert (page.skip, page.has_more) == (0, True)


async def test_skip_mode_takes_the_skip_of_the_page(database):
    page = await with_window().paginate(limit=2, skip=1)

    assert ranks(page) == [1, 2]
    assert page.total == 10
    assert page.skip == 1


async def test_cursor_mode_is_not_refused_and_counts_all_rows(database):
    first = await Entry.find().sort("rank").paginate(limit=2)

    page = await with_window().paginate(limit=2, cursor=first.next, count=True)

    assert ranks(page) == [2, 3]
    assert page.total == 10


async def test_after_mode_is_not_refused_and_counts_all_rows(database):
    anchor = (await Entry.find(Entry.rank == 1).to_list())[0].id

    page = await with_window().paginate(limit=2, after=anchor, count=True)

    assert ranks(page) == [2, 3]
    assert page.total == 10


async def test_every_page_of_a_walk_gives_the_same_rows_as_a_plain_query(
    database,
):
    seen: list[int] = []
    page = await with_window().paginate(limit=4)
    seen += ranks(page)
    while page.next:
        page = await with_window().paginate(limit=4, cursor=page.next)
        seen += ranks(page)

    assert seen == list(range(10))


async def test_the_limit_of_the_page_wins_over_a_smaller_one_of_the_query(
    database,
):
    page = await Entry.find(limit=1).sort("rank").paginate(limit=3)

    assert ranks(page) == [0, 1, 2]
    assert page.total == 10


async def test_the_total_counts_the_filter_but_not_skip_and_limit(database):
    query = Entry.find(Entry.rank >= 4, skip=1, limit=2).sort("rank")

    page = await query.paginate(limit=3)

    assert ranks(page) == [4, 5, 6]
    assert page.total == 6


async def test_the_query_keeps_its_own_window_after_paginate(database):
    query = with_window()

    await query.paginate(limit=2)

    assert [r.rank for r in await query.to_list()] == [3, 4, 5, 6, 7]


async def test_an_id_that_is_not_there_is_still_refused_by_after(database):
    with pytest.raises(AnchorNotFoundError):
        await with_window().paginate(limit=2, after=PydanticObjectId())
