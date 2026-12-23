"""`to_list()` gives every row in order however many there are, `to_list(n)`
gives the first n and a query with no match gives an empty list
(docs/odm/find.md). The counts straddle 500 and 1000 rows, where a long read
is worked through in parts. That a long read leaves the event loop free is
on no docs page: it waits for the sentence (finding F1) and has no test."""

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature

PART = 500


class Row(Document):
    number: int


@pytest.fixture
async def database():
    async with init(Row) as database:
        yield database


async def fill(count):
    await Row.get_pymongo_collection().insert_many(
        [{"number": number} for number in range(count)]
    )


@pytest.mark.parametrize("count", [PART - 1, PART, PART + 1, 2 * PART + 7])
async def test_every_row_comes_back_in_order_across_the_part_boundary(
    database, count
):
    await fill(count)

    result = await Row.find_all().sort("number").to_list()

    assert [row.number for row in result] == list(range(count))
    assert all(isinstance(row, Row) for row in result)


async def test_a_length_and_the_empty_result_work_on_a_large_collection(
    database,
):
    await fill(PART + 25)

    assert [
        row.number for row in await Row.find_all().sort("number").to_list(12)
    ] == list(range(12))
    assert await Row.find(Row.number == -1).to_list() == []
