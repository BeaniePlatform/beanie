"""The options of a find that have no sense for `distinct()` are refused
before any command is sent, with a `QueryError` and a hint, on the model and
on a query alike (docs/odm/query-options.md, "Options a write refuses" and the
table of the options)."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.commands import CommandLog
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.unit


class Shop(Document):
    country: str = ""


@pytest.fixture
async def sent():
    log = CommandLog()
    async with scratch_database("distinct_opt", listeners=[log]) as database:
        await init_on(database, Shop)
        await Shop(country="DE").insert()
        log.clear()
        yield log


GIVEN = {
    "ignore_cache": True,
    "fetch_links": True,
    "nesting_depth": 1,
    "nesting_depths_per_field": {"owner": 1},
}

CALLS = {
    "the model": lambda options: Shop.distinct("country", **options),
    "a query": lambda options: Shop.find().distinct("country", **options),
}


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("option", GIVEN)
async def test_an_option_that_does_not_apply_is_refused_before_the_server(
    sent, call, option
):
    with pytest.raises(QueryError) as caught:
        await CALLS[call]({option: GIVEN[option]})

    assert str(caught.value).startswith(f"distinct() does not take {option}")
    assert caught.value.beanie_hint == f"Leave {option} out of distinct()."
    assert caught.value.beanie_code == "query_option_refused"
    assert sent.names == []


async def test_the_options_of_the_query_itself_are_accepted(sent):
    query = Shop.find(fetch_links=True, nesting_depth=1, ignore_cache=True)

    assert await query.distinct("country") == ["DE"]
