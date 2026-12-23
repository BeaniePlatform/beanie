"""What the accumulators of a group do with a null and a missing value, and the
values the other accumulators give on data (docs/frame/group.md,
docs/frame/when.md)."""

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


def notes():
    return FrameNote.find().frame()


@pytest.fixture
async def amounts(database):
    await put(
        {"name": "a", "amount": None, "order": 1},
        {"name": "b", "order": 2},
        {"name": "c", "amount": 2.0, "order": 3},
        {"name": "d", "amount": 4.0, "order": 4},
    )


async def test_sum_avg_min_max_skip_null_and_missing(amounts):
    row = (
        await notes()
        .group_by()
        .agg(
            total=agg.Sum("amount"),
            mean=agg.Avg("amount"),
            low=agg.Min("amount"),
            high=agg.Max("amount"),
        )
        .to_list()
    )[0]
    assert (row["total"], row["mean"], row["low"], row["high"]) == (
        6.0,
        3.0,
        2.0,
        4.0,
    )


async def test_count_counts_rows_with_null_and_missing(amounts):
    row = (await notes().group_by().agg(n=agg.Count()).to_list())[0]
    assert row["n"] == 4


async def test_first_and_last_keep_a_null(amounts):
    row = (
        await notes()
        .sort("order")
        .group_by()
        .agg(first=agg.First("amount"), last=agg.Last("amount"))
        .to_list()
    )[0]
    assert row["first"] is None
    assert row["last"] == pytest.approx(4.0)


async def test_count_distinct_counts_a_null_as_a_value(database):
    await put(
        {"name": "a", "amount": None, "order": 1},
        {"name": "c", "amount": 2.0, "order": 2},
        {"name": "d", "amount": 4.0, "order": 3},
    )
    row = (
        await notes()
        .group_by()
        .agg(kinds=agg.CountDistinct("amount"))
        .to_list()
    )[0]
    assert row["kinds"] == 3


async def test_the_other_accumulators_give_their_values_on_data(database):
    await put(
        *[
            {"name": "a", "coupon": "k", "amount": value, "order": 1}
            for value in (2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0)
        ]
    )
    [row] = (
        await notes()
        .group_by("name")
        .agg(
            std=agg.Std("amount"),
            std_pop=agg.StdPop("amount"),
            pushed=agg.Push("amount"),
            distinct=agg.AddToSet("amount"),
            median=agg.Median("amount"),
            q=agg.Quantile("amount", 0.5),
        )
        .to_list()
    )
    # the classic example: mean 5, population standard deviation exactly 2
    assert row["std_pop"] == pytest.approx(2.0)
    assert row["std"] == pytest.approx((32 / 7) ** 0.5)  # divides by n - 1
    assert sorted(row["pushed"]) == [2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0]
    assert sorted(row["distinct"]) == [2.0, 4.0, 5.0, 7.0, 9.0]
    # exact, as in pandas: the mean of the two middle values 4 and 5
    assert row["median"] == pytest.approx(4.5)
    assert row["q"] == pytest.approx(4.0)
