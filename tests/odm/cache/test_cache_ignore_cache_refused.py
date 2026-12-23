"""`ignore_cache` where it has no sense (docs odm/query-options.md "Options a
write refuses"): a write and `distinct` refuse it with a `QueryError` and a
hint, before anything is sent to the server, and a class-level call says the
same as the call on a query."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Country(Document):
    code: str

    class Settings:
        use_cache = True


WRITE_TEXT = (
    "update() does not take ignore_cache from the query: a write does not "
    "read the query cache."
)
WRITE_HINT = "Leave ignore_cache out of the write call and out of find()."
DISTINCT_TEXT = (
    "distinct() does not take ignore_cache: distinct never uses the query "
    "cache."
)
DISTINCT_HINT = "Leave ignore_cache out of distinct()."


async def test_update_all_refuses_ignore_cache_with_the_text_of_a_query_write():
    async with init(Country):
        with pytest.raises(QueryError) as from_query:
            Country.find(ignore_cache=True).update({"$set": {"code": "b"}})
        with pytest.raises(QueryError) as from_class:
            await Country.update_all(
                {"$set": {"code": "b"}}, ignore_cache=True
            )

    assert str(from_query.value) == WRITE_TEXT
    assert str(from_class.value) == WRITE_TEXT
    assert from_query.value.beanie_hint == WRITE_HINT
    assert from_class.value.beanie_hint == WRITE_HINT
    assert from_class.value.__cause__ is None


async def distinct_on_class() -> list:
    return await Country.distinct("code", ignore_cache=True)


async def distinct_on_query() -> list:
    return await Country.find().distinct("code", ignore_cache=True)


@pytest.mark.parametrize(
    "distinct", [distinct_on_class, distinct_on_query], ids=["class", "query"]
)
async def test_distinct_refuses_ignore_cache_before_the_server(distinct):
    async with init(Country):
        await Country(code="CR").insert()
        with pytest.raises(QueryError) as caught:
            await distinct()

    assert str(caught.value) == DISTINCT_TEXT
    assert caught.value.beanie_hint == DISTINCT_HINT
    assert caught.value.__cause__ is None
