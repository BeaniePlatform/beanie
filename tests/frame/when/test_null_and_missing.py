"""A field that is null in one row and missing in another (docs/frame/when.md):
a filter, a group, a sort, `unique` and `count` treat the two as the rules of
the page say."""

import pytest

from beanie import Document, agg
from tests.support.database import init

pytestmark = pytest.mark.feature


class FrameNote(Document):
    """A model with a field that is null in one row and missing in another."""

    name: str
    coupon: str | None = None
    amount: float | None = None
    order: int = 0


@pytest.fixture
async def database():
    async with init(FrameNote) as database:
        yield database


async def put(*documents):
    collection = FrameNote.get_pymongo_collection()
    await collection.insert_many([dict(d) for d in documents])


def names(rows):
    return sorted(row["name"] for row in rows)


def notes():
    return FrameNote.find().frame()


@pytest.fixture
async def coupons(database):
    await put(
        {"name": "a", "coupon": None, "amount": None, "order": 1},
        {"name": "b", "order": 2},
        {"name": "c", "coupon": "X", "amount": 3.0, "order": 3},
    )


async def test_a_filter_on_none_matches_null_and_missing(coupons):
    rows = await notes().filter({"coupon": None}).to_list()
    assert names(rows) == ["a", "b"]


async def test_exists_false_finds_only_the_missing_field(coupons):
    rows = await notes().filter({"coupon": {"$exists": False}}).to_list()
    assert names(rows) == ["b"]


async def test_a_comparison_matches_neither_null_nor_missing(coupons):
    rows = await notes().filter(FrameNote.amount < 5).to_list()
    assert names(rows) == ["c"]


async def test_group_by_puts_null_and_missing_in_one_group(coupons):
    rows = await notes().group_by("coupon").agg(n=agg.Count()).to_list()
    by_coupon = {row["coupon"]: row["n"] for row in rows}
    assert by_coupon == {None: 2, "X": 1}


async def test_sort_puts_null_and_missing_before_any_value(coupons):
    rows = await notes().sort("coupon").to_list()
    assert names(rows[:2]) == ["a", "b"]
    assert rows[2]["name"] == "c"


async def test_unique_keeps_one_row_for_null_and_missing(coupons):
    rows = await notes().unique("coupon").to_list()
    assert len(rows) == 2
    assert sum(1 for row in rows if row.get("coupon") is None) == 1


async def test_count_counts_every_row(coupons):
    rows = await notes().count().to_list()
    assert rows == [{"count": 3}]
