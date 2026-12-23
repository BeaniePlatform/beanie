"""Every write makes its own revision: two writes never share one (the value
is made, not a constant)."""

import pytest

from beanie import Document
from beanie._odm.row_gateway import RowGateway
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class Counter(Document):
    n: int = 0

    class Settings:
        use_revision = True


@pytest.fixture
async def database():
    async with init(Counter) as database:
        yield database


async def _revision(counter: Counter) -> object:
    row = await Counter.get_pymongo_collection().find_one({"_id": counter.id})
    return row["_revision_id"]


async def test_two_updates_by_query_write_two_different_revisions(database):
    counter = await Counter().insert()
    seen = [await _revision(counter)]
    for value in (1, 2):
        await Counter.find(Counter.id == counter.id).update(Set({"n": value}))
        seen.append(await _revision(counter))
    assert len(set(seen)) == 3


async def test_two_raw_rows_get_two_different_revisions(database):
    gateway = RowGateway(Counter, database)
    first = gateway.with_revision({"n": 1})
    second = gateway.with_revision({"n": 2})
    assert first["_revision_id"] != second["_revision_id"]
