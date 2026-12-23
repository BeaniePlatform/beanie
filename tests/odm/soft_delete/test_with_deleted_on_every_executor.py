"""The mark of a soft delete is never lost on any executor (row D11). Each way
a query runs is asked for a model with one live and one marked row: without
`with_deleted` it sees the live row only, with it both. A new executor that
drops the flag fails here."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import DocumentNotFoundError
from tests.support.database import init

pytestmark = pytest.mark.contract


class Entry(Document):
    n: int = 0

    class Settings:
        use_soft_delete = True


class OnlyN(BaseModel):
    n: int


@pytest.fixture
async def rows():
    async with init(Entry) as database:
        await Entry(n=1).insert()
        gone = await Entry(n=2).insert()
        await gone.delete()
        yield database


async def _ns(query):
    return sorted(item.n for item in await query.to_list())


# name -> the n of the rows the executor sees, given with_deleted
READS = {
    "to_list": lambda w: _ns(Entry.find(with_deleted=w)),
    "to_list_with_links": lambda w: _ns(
        Entry.find(with_deleted=w, fetch_links=True)
    ),
    "to_list_sorted_limited": lambda w: _ns(
        Entry.find(with_deleted=w).sort("n").limit(10)
    ),
    "to_list_projected": lambda w: _projected(w),
    "count": lambda w: _count(Entry.find(with_deleted=w)),
    "count_of_find_one": lambda w: _count_one(w),
    "exists": lambda w: _exists(w),
    "distinct": lambda w: _distinct(w),
    "aggregate": lambda w: _aggregate(w),
    "sum": lambda w: _sum(w),
    "first": lambda w: _first(w),
    "find_one_by_filter": lambda w: _one_by_filter(w),
    "get": lambda w: _get(w),
    "paginate": lambda w: _paginate(w),
    "frame": lambda w: _frame(w),
}


async def _projected(w):
    found = await Entry.find(with_deleted=w).project(OnlyN).to_list()
    return sorted(item.n for item in found)


async def _count(query):
    return list(range(1, await query.count() + 1))


async def _count_one(w):
    return list(range(1, await Entry.find_one(with_deleted=w).count() + 1))


async def _exists(w):
    marked = await Entry.find(Entry.n == 2, with_deleted=w).exists()
    live = await Entry.find(Entry.n == 1, with_deleted=w).exists()
    return ([1] if live else []) + ([2] if marked else [])


async def _distinct(w):
    return sorted(await Entry.find(with_deleted=w).distinct("n"))


async def _aggregate(w):
    found = (
        await Entry.find(with_deleted=w)
        .aggregate([{"$project": {"n": 1, "_id": 0}}])
        .to_list()
    )
    return sorted(row["n"] for row in found)


async def _sum(w):
    total = await Entry.find(with_deleted=w).sum(Entry.n)
    return [1] if total == 1 else [1, 2]


async def _first(w):
    first = await Entry.find(Entry.n == 2, with_deleted=w).first_or_none()
    live = await Entry.find(Entry.n == 1, with_deleted=w).first_or_none()
    return ([1] if live else []) + ([2] if first else [])


async def _one_by_filter(w):
    marked = await Entry.find_one(Entry.n == 2, with_deleted=w)
    live = await Entry.find_one(Entry.n == 1, with_deleted=w)
    return ([1] if live else []) + ([2] if marked else [])


async def _paginate(w):
    page = await Entry.find(with_deleted=w).sort("n").paginate(limit=10)
    return sorted(item.n for item in page.items)


async def _frame(w):
    frame = Entry.find(with_deleted=w).frame()
    return sorted(row["n"] for row in await frame.to_list())


async def _get(w):
    live = await Entry.find_one(Entry.n == 1)
    marked = await Entry.find_one(Entry.n == 2, with_deleted=True)
    got_live = await Entry.get(live.id, with_deleted=w)
    got_marked = await Entry.get(marked.id, with_deleted=w)
    return ([1] if got_live else []) + ([2] if got_marked else [])


@pytest.mark.parametrize("name", sorted(READS))
async def test_a_read_sees_the_live_row_only_without_the_flag(rows, name):
    assert await READS[name](False) == [1]


@pytest.mark.parametrize("name", sorted(READS))
async def test_a_read_sees_the_marked_row_with_the_flag(rows, name):
    assert await READS[name](True) == [1, 2]


async def test_update_many_touches_the_live_row_only_without_the_flag(rows):
    result = await Entry.find(Entry.n > 0).update_many({"$set": {"n": 5}})
    assert result.modified_count == 1


async def test_update_many_touches_the_marked_row_with_the_flag(rows):
    result = await Entry.find(Entry.n > 0, with_deleted=True).update_many(
        {"$set": {"n": 5}}
    )
    assert result.modified_count == 2


async def test_replace_one_finds_the_marked_row_only_with_the_flag(rows):
    with pytest.raises(DocumentNotFoundError):
        await Entry.find_one(Entry.n == 2).replace_one(Entry(n=9))
    await Entry.find_one(Entry.n == 2, with_deleted=True).replace_one(
        Entry(n=9)
    )
    assert await Entry.find_one(Entry.n == 9, with_deleted=True)
