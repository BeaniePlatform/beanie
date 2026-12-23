"""`top` gives the most common values with their count, `sample` gives n rows of
the collection (docs/frame/group.md)."""

import pytest

from beanie import Document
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


async def test_top_gives_the_most_common_values_with_their_count(database):
    await put(
        {"name": "x", "order": 1},
        {"name": "x", "order": 2},
        {"name": "x", "order": 3},
        {"name": "y", "order": 4},
        {"name": "y", "order": 5},
        {"name": "z", "order": 6},
    )
    rows = await notes().top("name", n=2).to_list()
    assert [(r["name"], r["count"]) for r in rows] == [("x", 3), ("y", 2)]


async def test_sample_gives_n_rows_of_the_collection(database):
    await put(*[{"name": f"n{i}", "order": i} for i in range(20)])
    rows = await notes().sample(5).to_list()
    assert len(rows) == 5
    assert len({row["name"] for row in rows}) == 5
