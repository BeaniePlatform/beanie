"""A session that is not a client session is refused at the call of every
search entry, with a `UsageError` and a hint, like `find()` does (nothing is
sent and nothing is awaited)."""

import pytest

from beanie import Document, search
from beanie.exceptions import UsageError
from beanie.fields import SearchIndex, VectorIndex
from tests.support.commands import CommandLog
from tests.support.database import init_on, scratch_database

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
async def sent():
    log = CommandLog()
    async with scratch_database("search_session", listeners=[log]) as database:
        await init_on(database, Article, skip_search_indexes=True)
        log.clear()
        yield log


def words():
    return search.SearchText("cat", path=Article.title)


def keyword_leg():
    return Article.search(words())


def vector_leg():
    return Article.vector_search([0.1, 0.2], path="embedding", limit=3)


CALLS = {
    "Model.search": lambda: Article.search(words(), session="x"),
    "Model.vector_search": lambda: Article.vector_search(
        [0.1, 0.2], path="embedding", limit=3, session="x"
    ),
    "Model.rank_fusion": lambda: Article.rank_fusion(
        limit=3, keyword=keyword_leg(), semantic=vector_leg(), session="x"
    ),
    "Model.find_similar": lambda: Article(
        title="a", embedding=[0.1, 0.2]
    ).find_similar(limit=3, session="x"),
    "FindMany.search": lambda: Article.find().search(words(), session="x"),
    "FindMany.vector_search": lambda: Article.find().vector_search(
        [0.1, 0.2], path="embedding", limit=3, session="x"
    ),
    "FindMany.rank_fusion": lambda: Article.find().rank_fusion(
        {"keyword": keyword_leg(), "semantic": vector_leg()},
        limit=3,
        session="x",
    ),
}


@pytest.mark.parametrize("call", CALLS)
def test_a_session_that_is_not_a_client_session_is_refused_at_the_call(
    sent, call
):
    with pytest.raises(UsageError) as caught:
        CALLS[call]()

    assert "session= takes a client session or None, got str" in str(
        caught.value
    )
    assert caught.value.beanie_hint is not None
    assert sent.names == []
