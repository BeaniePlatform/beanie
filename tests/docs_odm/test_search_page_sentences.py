"""docs/odm/atlas-search.md, vector-search.md and hybrid-search.md: the score
models of the examples are plain pydantic models (BEANI-2362: F42), and a
vector of the wrong length is refused at the call by `EmbeddingDimensionError`
(F48). The score models are read from the pages, run against a model with the
page's indexes, and `project()` builds the pipeline; no Atlas Search server is
needed because nothing is sent."""

import re
from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document, search
from beanie.exceptions import (
    CollectionNotInitializedError,
    EmbeddingDimensionError,
)
from beanie.fields import (
    RankFusionDetails,
    RankFusionScore,
    SearchIndex,
    SearchScore,
    VectorIndex,
    VectorSearchScore,
)
from tests.support.database import init, require_atlas_search
from tests.support.process import REPOSITORY
from tests.support.search import eventually

DOCS = REPOSITORY / "docs" / "odm"

SUBCLASS_SENTENCE = (
    "A projection model is a plain pydantic model, not a subclass of the "
    "document: a subclass of a `Document` is a document of its own that "
    "`init_beanie` did not get, so reading the results with it raises "
    "`CollectionNotInitializedError`."
)
DIMENSIONS = (
    "- If the vector you search with does not have the number of dimensions "
    "of the index, `EmbeddingDimensionError` is raised at the call, before "
    "MongoDB is asked. This happens, for example, with `find_similar(limit=5)` "
    "on a document whose vector is an empty list `[]`."
)


class Article(Document):
    title: str
    body: str
    year: int = 2020

    class Settings:
        name = "doc_search_sentences_article"
        search_indexes = [SearchIndex(name="default", dynamic=True)]


class Product(Document):
    title: str
    category: str = "x"
    embedding: list[float] | None = None

    class Settings:
        name = "doc_search_sentences_product"
        search_indexes = [
            VectorIndex(
                name="v", path="embedding", dimensions=3, similarity="cosine"
            ),
            SearchIndex(name="default", dynamic=True),
        ]


def score_model_of(page: str, heading: str, base_names: dict[str, Any]) -> Any:
    """The class that the code block under `heading` of `page` defines, made
    with the names of `base_names` (what the page's earlier blocks import)."""
    text = (DOCS / page).read_text(encoding="utf8")
    section = text.split(heading, 1)[1].split("\n## ", 1)[0]
    block = section.split("```python\n", 1)[1].split("```", 1)[0]
    found = re.search(
        r"^class (\w+)\(.*?\n(?=\n\n|\Z)", block, re.MULTILINE | re.DOTALL
    )
    assert found is not None
    namespace: dict[str, Any] = {
        "BaseModel": BaseModel,
        "Any": Any,
        "SearchScore": SearchScore,
        "VectorSearchScore": VectorSearchScore,
        "RankFusionScore": RankFusionScore,
        "RankFusionDetails": RankFusionDetails,
        **base_names,
    }
    exec(found.group(0), namespace)  # the class statement of the page
    return namespace[found.group(1)]


@pytest.fixture
async def models(fresh: Any) -> None:
    await fresh(Article, Product, skip_search_indexes=True)


def code_of(page: str, heading: str) -> str:
    text = (DOCS / page).read_text(encoding="utf8")
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


@pytest.mark.parametrize(
    "page, heading",
    [
        ("atlas-search.md", "## Read the score"),
        ("vector-search.md", "### Read the score"),
        ("hybrid-search.md", "## Read the scores"),
    ],
)
def test_the_score_model_of_a_page_is_a_plain_model(
    models: None, page: str, heading: str
):
    score = score_model_of(
        page, heading, {"Article": Article, "Product": Product}
    )
    assert issubclass(score, BaseModel)
    assert not issubclass(score, Document)
    assert re.search(
        r"^class \w+\(BaseModel\):", code_of(page, heading), re.MULTILINE
    )


def test_the_page_says_why_a_projection_is_not_a_subclass():
    page = (DOCS / "atlas-search.md").read_text(encoding="utf8")
    assert SUBCLASS_SENTENCE in " ".join(page.split())


@pytest.mark.atlas
async def test_the_score_model_of_atlas_search_reads_the_score_and_a_subclass_fails():
    await require_atlas_search()

    class ArticleWithScore(Article):
        score: float = SearchScore()

    async with init(Article, wait_for_search_indexes=True):
        await Article.insert_many(
            [
                Article(title="cat sat", body="cat"),
                Article(title="dog", body="dog"),
            ]
        )
        score = score_model_of(
            "atlas-search.md", "## Read the score", {"Article": Article}
        )
        query = Article.search(search.SearchText("cat", path=Article.body))
        rows = await eventually(
            lambda: query.project(score).to_list(),
            lambda found: len(found) == 1,
            "the search finds the cat article",
        )
        assert [(row.title, row.score > 0) for row in rows] == [
            ("cat sat", True)
        ]
        with pytest.raises(CollectionNotInitializedError, match="not set up"):
            await query.project(ArticleWithScore).to_list()


async def test_a_vector_of_the_wrong_length_is_refused_at_the_call(fresh: Any):
    await fresh(Product, skip_search_indexes=True)
    empty = Product(title="a", embedding=[])
    with pytest.raises(EmbeddingDimensionError, match="has 0 numbers"):
        empty.find_similar(limit=5)
    with pytest.raises(EmbeddingDimensionError, match="has 2 numbers"):
        Product.vector_search([1.0, 0.0], path=Product.embedding, limit=2)
    page = (DOCS / "vector-search.md").read_text(encoding="utf8")
    assert DIMENSIONS in page
    assert "MongoDB raises `OperationFailure`" not in page
