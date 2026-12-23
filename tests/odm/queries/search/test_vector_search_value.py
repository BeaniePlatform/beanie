"""The vector given to vector_search() is checked when the query is built
(BEANI-1690): a sequence of finite numbers as long as the index says. Before,
a number or None raised a bare TypeError, a numpy array failed at the driver
with InvalidDocument, and a vector of the wrong size or of strings was sent
to the server."""

from dataclasses import dataclass

import pytest

from beanie import Document
from beanie.exceptions import (
    BeanieError,
    EmbeddingDimensionError,
    QueryError,
)
from beanie.fields import VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.contract


@dataclass
class QueryResult:
    embeddings: list[list[float]]


class Emb(Document):
    embedding: list[float] = []

    class Settings:
        search_indexes = [
            VectorIndex(
                name="emb_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]


@pytest.fixture
async def emb():
    async with init(Emb, skip_search_indexes=True) as database:
        yield database


def search(value):
    return Emb.find_all().vector_search(value, path="embedding", limit=1)


@pytest.mark.parametrize(
    "value", [5, None, 1.5, b"abc", {"a": 1}], ids=lambda v: repr(v)
)
def test_a_value_that_is_not_a_list_of_numbers_is_refused(emb, value):
    with pytest.raises(QueryError, match="query_vector") as caught:
        search(value)
    assert isinstance(caught.value, BeanieError)
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "value",
    [["a", "b", "c"], [1.0, "2", 3.0], [1.0, None, 3.0], [True, 0.5, 0.5]],
    ids=lambda v: repr(v),
)
def test_an_element_that_is_not_a_number_is_refused(emb, value):
    with pytest.raises(QueryError, match="query_vector") as caught:
        search(value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "value",
    [[1.0, float("nan"), 0.0], [1.0, float("inf"), 0.0]],
    ids=lambda v: repr(v),
)
def test_a_number_that_is_not_finite_is_refused(emb, value):
    with pytest.raises(QueryError, match="finite"):
        search(value)


@pytest.mark.parametrize("value", [[1.0], [1.0, 2.0, 3.0, 4.0], []])
def test_a_vector_of_another_size_is_refused(emb, value):
    with pytest.raises(
        EmbeddingDimensionError, match="3 dimensions"
    ) as caught:
        search(value)
    assert f"{len(value)}" in str(caught.value)
    assert caught.value.beanie_hint


def test_a_numpy_array_is_taken_and_turned_into_floats(emb):
    numpy = pytest.importorskip("numpy")
    query = search(numpy.array([1, 2, 3], dtype=numpy.float32))
    vector = query.build_aggregation_pipeline()[0]["$vectorSearch"][
        "queryVector"
    ]
    assert vector == [1.0, 2.0, 3.0]
    assert all(type(x) is float for x in vector)


def test_a_list_a_tuple_and_integers_are_taken(emb):
    for value in ([1, 2, 3], (1.0, 2.0, 3.0)):
        stage = search(value).build_aggregation_pipeline()[0]["$vectorSearch"]
        assert stage["queryVector"] == [1.0, 2.0, 3.0]


@dataclass
class BadEmbedder:
    """An embedder that gives back for a query what the test says."""

    answer: list | None = None

    async def embed_documents(self, documents, *, settings=None):
        raise AssertionError

    async def embed_query(self, query, *, settings=None):
        return QueryResult(self.answer)


def _text_model(embeddings):
    class Texty(Document):
        embedding: list[float] = []
        description: str = ""

        class Settings:
            use_state_management = True
            search_indexes = [
                VectorIndex(
                    name="texty_index",
                    path="embedding",
                    dimensions=3,
                    similarity="cosine",
                    source="description",
                    embedder=BadEmbedder(answer=embeddings),
                    on_overflow="truncate",
                )
            ]

    return Texty


@pytest.mark.parametrize(
    "embeddings",
    [[[1.0, 2.0]], [[1.0, 2.0, 3.0], [1.0, 2.0, 3.0]], [], [5.0], [None]],
    ids=["short", "two-vectors", "none", "scalar", "none-vector"],
)
async def test_a_wrong_vector_from_the_embedder_is_a_beanie_error(
    emb, embeddings
):
    model = _text_model(embeddings)
    async with init(model, skip_search_indexes=True):
        query = model.find_all().vector_search(
            "shoes", path="embedding", limit=1
        )
        with pytest.raises(BeanieError):
            await query.resolve_query_text()


async def test_a_right_vector_from_the_embedder_is_turned_into_floats(emb):
    model = _text_model([[1, 2, 3]])
    async with init(model, skip_search_indexes=True):
        ready = (
            await model.find_all()
            .vector_search("shoes", path="embedding", limit=1)
            .resolve_query_text()
        )
        stage = ready.build_aggregation_pipeline()[0]["$vectorSearch"]
        assert stage["queryVector"] == [1.0, 2.0, 3.0]


@pytest.mark.parametrize("limit", [0, -1, True, 1.5, "3", None])
def test_a_limit_that_is_not_a_whole_number_of_at_least_one_is_refused(
    emb, limit
):
    with pytest.raises(QueryError, match="limit") as caught:
        Emb.find_all().vector_search(
            [1.0, 0.0, 0.0], path="embedding", limit=limit
        )
    assert caught.value.beanie_hint


@pytest.mark.parametrize("candidates", [4, 0, True, 2.5, "9"])
def test_a_candidate_count_below_the_limit_or_not_whole_is_refused(
    emb, candidates
):
    with pytest.raises(QueryError, match="num_candidates") as caught:
        Emb.find_all().vector_search(
            [1.0, 0.0, 0.0],
            path="embedding",
            limit=5,
            num_candidates=candidates,
        )
    assert caught.value.beanie_hint


def test_a_candidate_count_equal_to_the_limit_is_taken(emb):
    query = Emb.find_all().vector_search(
        [1.0, 0.0, 0.0], path="embedding", limit=5, num_candidates=5
    )
    stage = query.build_aggregation_pipeline()[0]["$vectorSearch"]
    assert stage["limit"] == 5
    assert stage["numCandidates"] == 5
