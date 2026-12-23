"""A window over rows with a tie, a null or no earlier row (docs/frame/series.md
"Windows")."""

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


async def test_rank_and_dense_rank_give_a_tie_the_same_number(database):
    await put(
        {"name": "a", "amount": 10.0, "order": 1},
        {"name": "b", "amount": 10.0, "order": 2},
        {"name": "c", "amount": 20.0, "order": 3},
    )
    rows = await (
        notes()
        .with_columns(
            rank=agg.Rank().over(sort="amount"),
            dense=agg.DenseRank().over(sort="amount"),
        )
        .sort("order")
        .to_list()
    )
    assert [row["rank"] for row in rows] == [1, 1, 3]
    assert [row["dense"] for row in rows] == [1, 1, 2]


async def test_shift_is_none_on_the_first_row(database):
    await put(
        {"name": "a", "amount": 10.0, "order": 1},
        {"name": "b", "amount": 20.0, "order": 2},
    )
    rows = await (
        notes()
        .with_columns(prev=agg.Shift("amount", -1).over(sort="order"))
        .sort("order")
        .to_list()
    )
    assert [row["prev"] for row in rows] == [None, 10.0]


async def test_running_values_skip_a_null(database):
    await put(
        {"name": "a", "amount": 3.0, "order": 1},
        {"name": "b", "amount": None, "order": 2},
        {"name": "c", "amount": 5.0, "order": 3},
    )
    rows = await (
        notes()
        .with_columns(
            top=agg.Max("amount").over(sort="order", window="running"),
            low=agg.Min("amount").over(sort="order", window="running"),
            total=agg.Sum("amount").over(sort="order", window="running"),
        )
        .sort("order")
        .to_list()
    )
    assert [row["top"] for row in rows] == [3.0, 3.0, 5.0]
    assert [row["low"] for row in rows] == [3.0, 3.0, 3.0]
    assert [row["total"] for row in rows] == [3.0, 3.0, 8.0]


async def test_the_sum_of_an_empty_window_is_zero(database):
    await put(
        {"name": "a", "amount": 3.0, "order": 1},
        {"name": "b", "amount": 4.0, "order": 2},
    )
    rows = await (
        notes()
        .with_columns(
            before=agg.Sum("amount").over(
                sort="order", window=agg.Rows(-3, -1)
            )
        )
        .sort("order")
        .to_list()
    )
    assert [row["before"] for row in rows] == [0, 3.0]
