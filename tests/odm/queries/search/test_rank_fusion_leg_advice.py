"""A search that is a leg of `rank_fusion()` cannot cut, sort or fetch links.
The error names the option that was used, says why, and the hint gives the
advice that fits that option (docs/odm/hybrid-search.md)."""

import pytest

from beanie import Document, search
from beanie.exceptions import SearchDefinitionError
from beanie.fields import SearchIndex, VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.unit


class Article(Document):
    title: str = ""
    embedding: list[float] = [0.0, 0.0]

    class Settings:
        search_indexes = [
            SearchIndex(name="default", dynamic=True),
            VectorIndex(
                name="article_vector",
                path="embedding",
                dimensions=2,
                similarity="cosine",
            ),
        ]


@pytest.fixture
async def database():
    async with init(Article, skip_search_indexes=True) as database:
        yield database


def words():
    return search.SearchText("cat", path=Article.title)


def semantic():
    return Article.vector_search([0.1, 0.2], path="embedding", limit=3)


# the option, the leg that uses it, the text and the hint it gets
LEGS = {
    "sort": (
        lambda: Article.find().sort("title").search(words()),
        "a fused result is ordered by the fusion score, not by a sort of a "
        "leg",
        "Remove sort() from that search; the rows come back by the fused "
        "score.",
    ),
    "skip": (
        lambda: Article.find().skip(2).search(words()),
        "a leg cannot skip rows: the fusion ranks whole lists",
        "Remove skip() from that search; skip rows of the fused result with "
        "rank_fusion(...).skip(n).",
    ),
    "limit": (
        lambda: Article.find().limit(5).search(words()),
        "the size of the fused result is the limit of rank_fusion()",
        "Remove limit() from that search and give limit= to rank_fusion() "
        "for the size of the result.",
    ),
    "fetch_links": (
        lambda: Article.find(fetch_links=True).search(words()),
        "a rank fusion does not load links",
        "Remove fetch_links from that search.",
    ),
}


@pytest.mark.parametrize("option", LEGS)
def test_the_advice_fits_the_option_the_leg_used(database, option):
    make_leg, why, hint = LEGS[option]

    with pytest.raises(SearchDefinitionError) as caught:
        Article.rank_fusion(limit=3, keyword=make_leg(), semantic=semantic())

    assert str(caught.value) == (
        f"rank_fusion(): 'keyword' cannot use {option}: {why}"
    )
    assert caught.value.beanie_hint == hint
