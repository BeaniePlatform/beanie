"""`search()` against a real Atlas Search server (docs/odm/atlas-search.md):
the operators find the documents, a find filter limits them, `count()` and
`exists()` look at the found rows only. Needs `mongodb/mongodb-atlas-local`."""

import pytest
from pydantic import BaseModel

from beanie import Document, search
from beanie.fields import SearchIndex, SearchScore, VectorIndex
from tests.support.database import init, require_atlas_search
from tests.support.search import eventually

pytestmark = [pytest.mark.feature, pytest.mark.atlas]


class SearchPipelineDoc(Document):
    title: str
    body: str = ""
    category: str = "misc"
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        search_indexes = [
            SearchIndex(name="text_index", dynamic=True),
            VectorIndex(
                name="vec_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            ),
        ]


class SearchPipelineResult(BaseModel):
    title: str
    score: float = SearchScore()


@pytest.fixture
async def database():
    await require_atlas_search()
    async with init(
        SearchPipelineDoc, wait_for_search_indexes=True
    ) as database:
        await SearchPipelineDoc.insert_many(
            [
                SearchPipelineDoc(
                    title="the black cat",
                    category="pets",
                    embedding=[1.0, 0.0, 0.0],
                ),
                SearchPipelineDoc(
                    title="a cat and a dog",
                    category="pets",
                    embedding=[0.9, 0.1, 0.0],
                ),
                SearchPipelineDoc(
                    title="stock market news",
                    category="news",
                    embedding=[0.0, 0.0, 1.0],
                ),
            ]
        )
        yield database


def cat_query():
    return SearchPipelineDoc.search(
        search.SearchText("cat", path=SearchPipelineDoc.title)
    )


def nothing_query():
    return SearchPipelineDoc.search(
        search.SearchText("zebra", path=SearchPipelineDoc.title)
    )


def vector_query(limit: int):
    return SearchPipelineDoc.vector_search(
        [1.0, 0.0, 0.0], path=SearchPipelineDoc.embedding, limit=limit
    )


async def test_search_finds_the_documents_with_a_score(database):
    results = await eventually(
        lambda: (
            SearchPipelineDoc.find_all(projection_model=SearchPipelineResult)
            .search(search.SearchText("cat", path=SearchPipelineDoc.title))
            .to_list()
        ),
        lambda rows: len(rows) == 2,
        "the search index did not find the two cat documents",
    )

    assert {r.title for r in results} == {"the black cat", "a cat and a dog"}
    assert all(r.score > 0 for r in results)


async def test_a_find_filter_limits_the_search(database):
    await eventually(
        cat_query().count,
        lambda count: count == 2,
        "the search index did not see the documents",
    )

    filtered = await (
        SearchPipelineDoc.find(SearchPipelineDoc.category == "news")
        .search(search.SearchText("market", path=SearchPipelineDoc.title))
        .to_list()
    )

    assert [r.title for r in filtered] == ["stock market news"]


async def test_compound_must_and_must_not(database):
    await eventually(
        cat_query().count,
        lambda count: count == 2,
        "the search index did not see the documents",
    )

    compound = await SearchPipelineDoc.search(
        search.Compound(
            must=[search.SearchText("cat", path=SearchPipelineDoc.title)],
            must_not=[search.SearchText("dog", path=SearchPipelineDoc.title)],
        )
    ).to_list()

    assert [r.title for r in compound] == ["the black cat"]


async def test_count_and_exists_look_at_the_found_rows_only(database):
    await eventually(
        cat_query().count,
        lambda count: count == 2,
        "the search index did not see the documents",
    )

    assert await cat_query().exists() is True
    assert await nothing_query().count() == 0
    assert await nothing_query().exists() is False
    assert (
        await SearchPipelineDoc.find(SearchPipelineDoc.category == "news")
        .search(search.SearchText("cat", path=SearchPipelineDoc.title))
        .count()
        == 0
    )


async def test_count_and_exists_of_a_vector_search_stop_at_its_limit(database):
    await eventually(
        vector_query(2).count,
        lambda count: count == 2,
        "the vector index did not see the documents",
    )

    assert await vector_query(1).count() == 1
    assert await vector_query(2).exists() is True


async def test_distinct_looks_at_the_found_rows_only(database):
    await eventually(
        cat_query().count,
        lambda count: count == 2,
        "the search index did not see the documents",
    )

    titles = await cat_query().distinct("title")

    assert sorted(titles) == ["a cat and a dog", "the black cat"]


async def test_first_or_none_is_a_found_row(database):
    await eventually(
        cat_query().count,
        lambda count: count == 2,
        "the search index did not see the documents",
    )

    first = await cat_query().first_or_none()

    assert first is not None
    assert "cat" in first.title
