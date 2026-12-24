"""A read query that was never awaited is not the result: iterating it,
taking its length or indexing it names the forgotten `await`."""

from collections.abc import Callable
from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import BeanieError, ModelError, QueryError
from beanie.fields import VectorIndex
from beanie.operators import All, In, NotIn
from tests.support.database import init

pytestmark = pytest.mark.feature


class Recipe(Document):
    title: str
    note: Any = None
    embedding: list[float] = []

    class Settings:
        search_indexes = [
            VectorIndex(
                name="recipe_embedding",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]


@pytest.fixture
async def recipes():
    async with init(Recipe, skip_search_indexes=True):
        await Recipe(title="soup").insert()
        yield


def _assert_names_the_await(use: Callable[[], Any], query_class: str) -> None:
    with pytest.raises(QueryError) as caught:
        use()
    error = caught.value
    assert isinstance(error, BeanieError)
    assert isinstance(error, TypeError)
    assert query_class in str(error)
    assert "unawaited query" in str(error)
    assert error.beanie_hint is not None
    assert "await" in error.beanie_hint
    assert "async for" in error.beanie_hint


def test_iterating_a_find_without_await_names_the_await(recipes):
    query: Any = Recipe.find()

    _assert_names_the_await(lambda: [recipe for recipe in query], "FindMany")
    _assert_names_the_await(lambda: list(query), "FindMany")


def test_the_length_of_a_find_without_await_names_the_await(recipes):
    query: Any = Recipe.find()

    _assert_names_the_await(lambda: len(query), "FindMany")


def test_indexing_a_find_without_await_names_the_await(recipes):
    query: Any = Recipe.find()

    _assert_names_the_await(lambda: query[0], "FindMany")


def test_using_a_find_one_as_a_sequence_names_the_await(recipes):
    query: Any = Recipe.find_one({"title": "soup"})

    _assert_names_the_await(lambda: list(query), "FindOne")
    _assert_names_the_await(lambda: len(query), "FindOne")
    _assert_names_the_await(lambda: query["title"], "FindOne")


def test_using_an_aggregation_as_a_sequence_names_the_await(recipes):
    query: Any = Recipe.aggregate([{"$match": {}}])

    _assert_names_the_await(lambda: list(query), "AggregationQuery")
    _assert_names_the_await(lambda: len(query), "AggregationQuery")
    _assert_names_the_await(lambda: query[0], "AggregationQuery")


def test_an_unawaited_find_given_as_the_query_vector_is_a_wrong_type(recipes):
    query: Any = Recipe.find()

    with pytest.raises(QueryError) as caught:
        Recipe.find_all().vector_search(query, path="embedding", limit=1)

    assert "query_vector takes a sequence of numbers" in str(caught.value)
    assert "got FindMany" in str(caught.value)
    assert "no dimension" not in str(caught.value)


def test_an_unawaited_find_is_not_the_list_of_a_list_operator(recipes):
    query: Any = Recipe.find()

    for operator in (In, NotIn, All):
        with pytest.raises(QueryError) as caught:
            operator(Recipe.title, query)

        name = operator.__name__
        assert f"{name}(title, ...) needs a list of values" in str(
            caught.value
        )
        assert "got FindMany" in str(caught.value)


def _assert_cannot_encode_a_find(error: ModelError) -> None:
    assert "Cannot encode a value of type" in str(error)
    assert "FindMany" in str(error)


async def test_an_unawaited_find_in_a_written_field_names_the_field(recipes):
    with pytest.raises(ModelError) as caught:
        await Recipe(title="stew", note=Recipe.find()).insert()

    _assert_cannot_encode_a_find(caught.value)
    assert "Recipe.note" in str(caught.value)


async def test_an_unawaited_find_as_a_value_of_a_query_is_not_encodable(
    recipes,
):
    recipe = await Recipe.find_one({"title": "soup"})
    assert recipe is not None

    for use in (
        lambda: Recipe.find(Recipe.note == Recipe.find()).to_list(),
        lambda: Recipe.find(In(Recipe.note, [Recipe.find()])).to_list(),
        lambda: recipe.set({Recipe.note: Recipe.find()}),
    ):
        with pytest.raises(ModelError) as caught:
            await use()
        _assert_cannot_encode_a_find(caught.value)
