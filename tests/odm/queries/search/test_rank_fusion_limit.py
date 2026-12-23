"""The `limit` of `rank_fusion()` is the size of the merged list
(docs/odm/hybrid-search.md): a whole number of at least 1, the rule of
`vector_search(limit=)`. 0, a negative number, None and a value that is not a
number are a `QueryError` with a hint at the call; a limit is never dropped
without a word."""

import pytest

from beanie import Document, search
from beanie.exceptions import QueryError
from beanie.fields import SearchIndex, VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.feature

VECTOR = [1.0, 0.0, 0.0]


class Shoe(Document):
    title: str = ""
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        search_indexes = [
            SearchIndex(name="default", dynamic=True),
            VectorIndex(
                name="shoe_vec",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            ),
        ]


@pytest.fixture
async def database():
    async with init(Shoe, skip_search_indexes=True) as database:
        yield database


def searches():
    return {
        "semantic": Shoe.vector_search(VECTOR, path="embedding", limit=3),
        "keyword": Shoe.search(search.SearchText("running", path="title")),
    }


@pytest.mark.parametrize("limit", [0, -1, None, "3", 2.5, True])
def test_a_limit_below_one_or_not_a_number_is_refused_at_the_call(
    database, limit
):
    with pytest.raises(QueryError) as caught:
        Shoe.rank_fusion(limit=limit, **searches())

    assert "limit must be a whole number of at least 1" in str(caught.value)
    assert "number of rows" in caught.value.beanie_hint
    assert "neighbors" not in caught.value.beanie_hint


def test_the_chain_form_refuses_a_zero_limit_too(database):
    with pytest.raises(QueryError, match="at least 1"):
        Shoe.find_all().rank_fusion(searches(), limit=0)


def test_a_limit_of_one_builds_the_limit_it_was_given(database):
    pipeline = Shoe.rank_fusion(limit=1, **searches()).to_pipeline()

    assert {"$limit": 1} in pipeline
