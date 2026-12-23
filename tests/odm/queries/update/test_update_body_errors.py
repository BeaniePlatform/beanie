"""A wrong update body is an `UpdateError` with a hint on every way to write
it, raised at the call, and nothing reaches the server (docs/odm/update.md,
"Options"); a wrong driver keyword is a `QueryError` that names it."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import BeanieError, QueryError, UpdateError
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.contract


class Account(Document):
    name: str = ""
    stock: int = 0


@pytest.fixture
async def database():
    async with init(Account) as database:
        await Account(name="a", stock=1).insert()
        yield database


BODIES = [{"password_hash": "S3CRET"}, {"$set": 5}]


async def find_update(body):
    await Account.find(Account.name == "a").update(body)


async def find_one_update(body):
    await Account.find_one(Account.name == "a").update(body)


async def update_many(body):
    await Account.find_all().update_many(body)


async def queued_update(body):
    async with BulkWriter() as bw:
        await Account.find(Account.name == "a").update(body, bulk_writer=bw)


@pytest.mark.parametrize(
    "way", [find_update, find_one_update, update_many, queued_update]
)
@pytest.mark.parametrize("body", BODIES, ids=["no-dollar", "operator-int"])
async def test_the_same_error_on_every_way(database, way, body):
    with pytest.raises(UpdateError) as caught:
        await way(body)
    assert isinstance(caught.value, BeanieError)
    assert caught.value.beanie_hint
    assert "S3CRET" not in str(caught.value)
    assert (await Account.find_one(Account.name == "a")) is not None


async def test_a_wrong_keyword_of_update_on_a_query_names_the_argument(
    database,
):
    with pytest.raises(QueryError) as caught:
        await Account.find(Account.stock == 1).update(
            Set({Account.stock: 2}), bogus=1
        )
    assert "'bogus'" in str(caught.value)
    assert (await Account.find_one()).stock == 1
