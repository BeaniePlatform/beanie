"""`Text` is accepted at the top level of a filter or in a branch of the
top-level `And`, and nowhere else (docs/odm/operators.md, "Text search").
Every read and write of a query refuses it inside `Or` with a `QueryError`
and a hint before a command is sent, not only `to_pipeline()`."""

from typing import Annotated

import pymongo
import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Indexed
from beanie.operators import And, Or, Text
from tests.support.commands import CommandLog
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Article(Document):
    title: Annotated[str, Indexed(index_type=pymongo.TEXT)] = ""
    views: int = 0


@pytest.fixture
async def sent():
    log = CommandLog()
    async with scratch_database("text_place", listeners=[log]) as database:
        await init_on(database, Article)
        await Article(title="sourdough bread", views=3).insert()
        log.clear()
        yield log


def misplaced():
    return Or(Text("bread"), Article.views > 1)


READS = {
    "to_pipeline": lambda query: query.to_pipeline(),
    "to_list": lambda query: query.to_list(),
    "count": lambda query: query.count(),
    "exists": lambda query: query.exists(),
    "first_or_none": lambda query: query.first_or_none(),
    "delete": lambda query: query.delete(),
}


async def run(name, query):
    result = READS[name](query)
    if hasattr(result, "__await__"):
        result = await result
    return result


@pytest.mark.parametrize("name", list(READS))
async def test_text_inside_or_is_refused_by_every_read_and_write(sent, name):
    query = Article.find(misplaced())

    with pytest.raises(QueryError) as caught:
        await run(name, query)

    assert "$text can only be at the top level" in str(caught.value)
    assert "top level of the filter" in caught.value.beanie_hint
    assert sent.names == []


async def test_find_one_refuses_text_inside_or_before_a_command(sent):
    with pytest.raises(QueryError) as caught:
        await Article.find_one(misplaced())

    assert caught.value.beanie_hint
    assert sent.names == []


async def test_text_inside_a_nested_and_is_refused_too(sent):
    query = Article.find(
        Or(And(Text("bread"), Article.views > 1), Article.views > 5)
    )

    with pytest.raises(QueryError):
        await query.count()

    assert sent.names == []


async def test_text_at_the_top_level_and_in_a_branch_of_and_still_run(sent):
    top = await Article.find(Text("bread")).to_list()
    branch = await Article.find(And(Text("bread"), Article.views > 1)).count()

    assert [row.views for row in top] == [3]
    assert branch == 1
