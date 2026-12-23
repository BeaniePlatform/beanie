"""A query has at most one source of rows: `search()`, `vector_search()` or
`rank_fusion()`. A second source of any kind, the same kind included, is a
`QueryError` that names the call (docs/odm/hybrid-search.md)."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import SearchIndex, VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.contract

KINDS = ("search", "vector", "fusion")

REFUSED = {
    ("search", "search"): "search() was already called",
    ("search", "vector"): "vector_search() cannot be combined",
    ("search", "fusion"): "rank_fusion() cannot be combined",
    ("vector", "search"): "search() cannot be combined",
    ("vector", "vector"): "vector_search() was already called",
    ("vector", "fusion"): "rank_fusion() cannot be combined",
    ("fusion", "search"): "search() cannot be combined",
    ("fusion", "vector"): "vector_search() cannot be combined",
    ("fusion", "fusion"): "rank_fusion() was already called",
}

ONCE_HINT = "Call {call} once; to combine searches use Model.rank_fusion(...)."
ALONE_HINT = (
    "Use one of them per query; to combine searches use rank_fusion alone."
)
HINTS = {
    ("search", "search"): ONCE_HINT.format(call="search()"),
    ("vector", "vector"): "Call vector_search() once, on the query that "
    "holds the filter: Model.find(...).vector_search(...).",
    ("fusion", "fusion"): ONCE_HINT.format(call="rank_fusion()"),
    ("search", "fusion"): "Call rank_fusion on its own: the searches go into "
    "rank_fusion, not before it.",
    ("vector", "fusion"): "Call rank_fusion on its own: the searches go into "
    "rank_fusion, not before it.",
    ("search", "vector"): ALONE_HINT,
    ("vector", "search"): ALONE_HINT,
    ("fusion", "search"): ALONE_HINT,
    ("fusion", "vector"): ALONE_HINT,
}

FIRST_STAGE = {
    "search": "$search",
    "vector": "$vectorSearch",
    "fusion": "$rankFusion",
}


class Product(Document):
    name: str = ""
    price: int = 0
    vec: list[float] = []

    class Settings:
        search_indexes = [
            SearchIndex(name="default", dynamic=True),
            VectorIndex(
                name="vec_index",
                path="vec",
                dimensions=3,
                similarity="cosine",
                filters=["price"],
            ),
        ]


def apply(query, kind):
    if kind == "search":
        return query.search({"text": {"query": "cat", "path": "name"}})
    if kind == "vector":
        return query.vector_search([0.1, 0.2, 0.3], path="vec", limit=3)
    legs = {
        "a": Product.find().search({"text": {"query": "x", "path": "name"}}),
        "b": Product.find().vector_search(
            [0.1, 0.2, 0.3], path="vec", limit=3
        ),
    }
    return query.rank_fusion(legs, limit=3)


@pytest.fixture
async def database():
    async with init(Product, skip_search_indexes=True) as database:
        yield database


@pytest.mark.parametrize("first", KINDS)
@pytest.mark.parametrize("second", KINDS)
def test_a_second_source_is_refused(database, first, second):
    with pytest.raises(QueryError) as caught:
        apply(apply(Product.find(), first), second)

    assert str(caught.value).startswith(REFUSED[first, second])
    assert caught.value.beanie_hint == HINTS[first, second]


@pytest.mark.parametrize("kind", KINDS)
def test_one_source_with_a_filter_starts_the_pipeline_with_its_stage(
    database, kind
):
    query = apply(Product.find(Product.price > 1), kind)

    stages = query.build_aggregation_pipeline()

    assert list(stages[0]) == [FIRST_STAGE[kind]]
