"""The public ways to read a model with soft delete hide a marked row unless
`with_deleted=True` (row D11, D19, D21). The matrix of
`test_with_deleted_on_every_executor.py` covers the executors of a query; this
one covers the entry points of the class, the aggregate helpers and the
refresh of one document. A new way to read that forgets the rule fails here.
The Atlas-only searches are pinned in `test_read_methods_with_deleted.py`."""

import pytest

from beanie import Document
from beanie.exceptions import DocumentNotFoundError
from tests.support.database import init

pytestmark = pytest.mark.contract


class Account(Document):
    n: int = 0
    m: int = 0

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def rows():
    async with init(Account) as database:
        await Account(n=1, m=5).insert()
        gone = await Account(n=2, m=1).insert()
        await gone.delete()
        yield database


async def _ns(query):
    return sorted(item.n for item in await query)


def _flag(w):
    return {"with_deleted": w}


READS = {
    "class_all": lambda w: _ns(Account.all(**_flag(w)).to_list()),
    "class_find_all": lambda w: _ns(Account.find_all(**_flag(w)).to_list()),
    "class_find_many": lambda w: _ns(Account.find_many(**_flag(w)).to_list()),
    "class_count": lambda w: _count(w),
    "class_distinct": lambda w: _distinct(w),
    "class_aggregate": lambda w: _aggregate(w),
    "class_sum": lambda w: _sum(w),
    "class_min": lambda w: _min(w),
    "class_max": lambda w: _max(w),
    "class_avg": lambda w: _avg(w),
    "query_min": lambda w: _min(w, Account.find(**_flag(w))),
    "query_max": lambda w: _max(w, Account.find(**_flag(w))),
    "query_avg": lambda w: _avg(w, Account.find(**_flag(w))),
    "refresh": lambda w: _refresh(w),
}


async def _count(w):
    return list(range(1, await Account.count(**_flag(w)) + 1))


async def _distinct(w):
    return sorted(await Account.distinct("n", **_flag(w)))


async def _aggregate(w):
    found = await Account.aggregate(
        [{"$project": {"n": 1, "_id": 0}}], **_flag(w)
    ).to_list()
    return sorted(row["n"] for row in found)


async def _sum(w):
    total = await Account.sum(Account.n, **_flag(w))
    return [1] if total == 1 else [1, 2]


async def _min(w, query=None):
    """The live row has m = 5, the marked one m = 1."""
    value = await (
        query.min(Account.m)
        if query is not None
        else Account.min(Account.m, **_flag(w))
    )
    return [1] if value == 5 else [1, 2]


async def _max(w, query=None):
    value = await (
        query.max(Account.n)
        if query is not None
        else Account.max(Account.n, **_flag(w))
    )
    return [1] if value == 1 else [1, 2]


async def _avg(w, query=None):
    value = await (
        query.avg(Account.n)
        if query is not None
        else Account.avg(Account.n, **_flag(w))
    )
    return [1] if value == 1 else [1, 2]


async def _refresh(w):
    live = await Account.find_one(Account.n == 1)
    marked = await Account.find_one(Account.n == 2, with_deleted=True)
    seen = []
    for document, n in ((live, 1), (marked, 2)):
        try:
            await document.refresh(**_flag(w))
        except DocumentNotFoundError:
            continue
        seen.append(n)
    return seen


@pytest.mark.parametrize("name", sorted(READS))
async def test_a_way_to_read_sees_the_live_row_only_without_the_flag(
    rows, name
):
    assert await READS[name](False) == [1]


@pytest.mark.parametrize("name", sorted(READS))
async def test_a_way_to_read_sees_the_marked_row_with_the_flag(rows, name):
    assert await READS[name](True) == [1, 2]


async def test_delete_all_marks_the_live_row_and_leaves_the_marked_one(rows):
    result = await Account.delete_all()
    # a soft delete marks the live row; the marked one is not touched again
    assert result.deleted_count == 1
    assert await Account.count() == 0
    assert await Account.count(with_deleted=True) == 2
